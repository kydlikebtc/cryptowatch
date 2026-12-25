"""common.watchdog：卡死会以非 0 退出，断网、休眠、长启动不会；退出前留下现场；一小时最多三次。

判断逻辑用假时钟逐次检查；「事件循环真的被同步代码堵死」用子进程实测。
"""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from common.watchdog import (
    EXIT_STALLED,
    STALL_CYCLES,
    Watchdog,
    WatchdogConfig,
    service_watchdog,
    stall_limit_s,
)

T0 = 1_797_984_000_000
HOUR_S = 3600.0


@dataclass
class Host:
    """一台假主机：两个时钟，加上「休眠」。`ticks_asleep` 是单调时钟在休眠时走不走。"""

    ticks_asleep: bool = False
    mono: float = 1000.0
    wall_ms: int = T0
    left: list[int] = field(default_factory=list)

    def now_ms(self) -> int:
        return self.wall_ms

    def monotonic(self) -> float:
        return self.mono

    def run(self, seconds: float) -> None:
        self.mono += seconds
        self.wall_ms += round(seconds * 1000)

    def sleep(self, seconds: float) -> None:
        self.wall_ms += round(seconds * 1000)
        if self.ticks_asleep:
            self.mono += seconds


@pytest.fixture
def ledger(tmp_path: Path) -> Path:
    return tmp_path / "app.status.json.watchdog"


@pytest.fixture
def cfg(ledger: Path) -> WatchdogConfig:
    return WatchdogConfig(stall_s=900, ledger=ledger)


@pytest.fixture(params=[False, True], ids=["mono_stops_asleep", "mono_runs_asleep"])
def host(request: pytest.FixtureRequest) -> Host:
    """macOS 与 Linux 的单调时钟在休眠时走不走不一样，两种都要对。"""
    return Host(ticks_asleep=request.param)


def make(cfg: WatchdogConfig, host: Host) -> Watchdog:
    return Watchdog(cfg, clock=host, monotonic=host.monotonic, leave=host.left.append)


def tick(dog: Watchdog, host: Host, seconds: float, *, beat_every: float | None = None) -> None:
    """按检查间隔走 `seconds` 秒；给了 `beat_every` 就每隔这么久走完一轮。"""
    step, since = dog.cfg.poll_s, 0.0
    for _ in range(round(seconds / step)):
        host.run(step)
        since += step
        if beat_every is not None and since >= beat_every:
            dog.beat()
            since = 0.0
        dog.check()


def events(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records]


def ctx_of(caplog: pytest.LogCaptureFixture, event: str) -> dict[str, Any]:
    record = next(r for r in caplog.records if r.getMessage() == event)
    found: dict[str, Any] = dict(record.__dict__["ctx"])
    return found


# ---------------------------------------------------------------- 门槛
@pytest.mark.parametrize(
    ("configured", "cycle", "expected"),
    [(900, 60, 900), (900, 300, 900), (900, 301, 903), (3600, 7200, 21_600), (0, 60, 0)],
)
def test_limit_never_falls_below_a_few_cycles(
    configured: float, cycle: float, expected: float
) -> None:
    """用户把周期调长、忘了调门槛时，不能把正常的一轮当成卡死；0 就是关闭，与周期无关。"""
    assert STALL_CYCLES == 3
    assert stall_limit_s(configured, cycle) == expected


def test_the_exit_code_is_a_failure() -> None:
    """compose 的 restart 策略与监控都靠非 0 分辨「自己退出」与「正常停机」。"""
    assert int(EXIT_STALLED) == 70


def test_exits_exactly_at_the_limit(cfg: WatchdogConfig, host: Host) -> None:
    dog = make(cfg, host)
    dog.beat()
    dog.check()
    tick(dog, host, 895)
    assert host.left == []
    tick(dog, host, 5)
    assert host.left == [EXIT_STALLED]


def test_a_loop_that_keeps_finishing_rounds_is_never_stopped(
    cfg: WatchdogConfig, host: Host
) -> None:
    """外网断开就是这样：每一轮都失败，但循环还在走。"""
    dog = make(cfg, host)
    tick(dog, host, 12 * HOUR_S, beat_every=60)
    assert host.left == []


def test_slow_rounds_just_under_the_limit_are_fine(cfg: WatchdogConfig, host: Host) -> None:
    dog = make(cfg, host)
    tick(dog, host, 6 * HOUR_S, beat_every=890)
    assert host.left == []


# ---------------------------------------------------------------- 启动
def test_the_first_round_gets_more_time(cfg: WatchdogConfig, host: Host) -> None:
    """首次启动的回补与重建要抢着用 CPU 和库，第一轮慢是正常的。"""
    dog = make(cfg, host)
    tick(dog, host, 1795)
    assert host.left == []
    dog.beat()
    dog.check()
    tick(dog, host, 895)
    assert host.left == []
    tick(dog, host, 5)
    assert host.left == [EXIT_STALLED], "走完第一轮之后就按平常的门槛"


def test_a_start_that_never_finishes_a_round_is_a_stall_too(
    cfg: WatchdogConfig, host: Host
) -> None:
    dog = make(cfg, host)
    tick(dog, host, 1800)
    assert host.left == [EXIT_STALLED]


def test_a_long_limit_also_covers_the_first_round(cfg: WatchdogConfig, host: Host) -> None:
    dog = make(replace(cfg, stall_s=3600), host)
    tick(dog, host, 3595)
    assert host.left == []
    tick(dog, host, 5)
    assert host.left == [EXIT_STALLED]


# ---------------------------------------------------------------- 休眠与时钟
def test_eight_hours_asleep_is_not_a_stall(
    cfg: WatchdogConfig, host: Host, caplog: pytest.LogCaptureFixture
) -> None:
    dog = make(cfg, host)
    dog.beat()
    dog.check()
    tick(dog, host, 600)
    host.sleep(8 * HOUR_S)
    with caplog.at_level(logging.INFO):
        dog.check()
    assert host.left == []
    assert ctx_of(caplog, "watchdog_rearmed")["asleep_s"] == pytest.approx(8 * HOUR_S)
    tick(dog, host, 895)
    assert host.left == [], "醒来重新计时：睡前攒的 10 分钟不算"
    tick(dog, host, 5)
    assert host.left == [EXIT_STALLED], "醒来之后真的卡住了，照样要退出"


def test_waking_up_every_few_minutes_never_adds_up(cfg: WatchdogConfig, host: Host) -> None:
    """合着盖时系统会不时醒几秒又睡回去；这些零碎时间攒起来也不算卡死。"""
    dog = make(cfg, host)
    dog.beat()
    dog.check()
    for _ in range(500):
        host.sleep(900)
        tick(dog, host, 30)
    assert host.left == []


def test_wall_clock_steps_do_not_trigger_or_hide_a_stall(cfg: WatchdogConfig, host: Host) -> None:
    dog = make(cfg, host)
    dog.beat()
    dog.check()
    tick(dog, host, 450)
    host.wall_ms -= 6 * 3_600_000  # 校时往回拨：单调时钟照走，计时不受影响
    tick(dog, host, 445)
    assert host.left == []
    tick(dog, host, 5)
    assert host.left == [EXIT_STALLED]


def test_wall_clock_jumping_ahead_only_delays(cfg: WatchdogConfig, host: Host) -> None:
    """往前跳与「单调时钟停走的休眠」分不清：按休眠处理，最多晚一个门槛才退出。"""
    dog = make(cfg, host)
    dog.beat()
    dog.check()
    tick(dog, host, 600)
    host.wall_ms += 3_600_000
    tick(dog, host, 895)
    assert host.left == []
    tick(dog, host, 10)
    assert host.left == [EXIT_STALLED]


def test_only_the_monotonic_clock_saw_the_sleep(cfg: WatchdogConfig, host: Host) -> None:
    """虚拟机里墙钟可能还停在睡前、单调时钟却已经走了八小时：哪个跳得远信哪个。"""
    dog = make(cfg, host)
    dog.beat()
    dog.check()
    host.mono += 8 * HOUR_S
    dog.check()
    tick(dog, host, 895)
    assert host.left == []
    tick(dog, host, 5)
    assert host.left == [EXIT_STALLED]


def test_a_wall_clock_running_fast_does_not_shorten_the_limit(
    cfg: WatchdogConfig, host: Host
) -> None:
    """墙钟每次多走一点、又没多到像休眠：攒的时间只按单调时钟算，不能提前退出。"""
    dog = make(cfg, host)
    dog.beat()
    dog.check()
    for _ in range(179):
        host.wall_ms += 20_000
        tick(dog, host, 5)
    assert host.left == []
    host.wall_ms += 20_000
    tick(dog, host, 5)
    assert host.left == [EXIT_STALLED]


# ---------------------------------------------------------------- 次数上限
def test_at_most_three_exits_an_hour(
    cfg: WatchdogConfig, ledger: Path, host: Host, caplog: pytest.LogCaptureFixture
) -> None:
    ledger.write_text(json.dumps({"exits_ms": [T0 - 1, T0 - 2, T0 - 3]}))
    dog = make(replace(cfg, startup_s=0), host)
    with caplog.at_level(logging.INFO):
        tick(dog, host, 1000)
        assert host.left == []
        assert "watchdog_exit_withheld" in events(caplog)
        tick(dog, host, HOUR_S - 1000 + 60)
    assert host.left == [EXIT_STALLED], "仍然卡着的话，腾出名额就退出"
    assert events(caplog).count("main_loop_stalled") == 1, "现场只留一次，不刷屏"


def test_without_a_ledger_it_reports_but_stays(
    cfg: WatchdogConfig, host: Host, caplog: pytest.LogCaptureFixture
) -> None:
    dog = make(replace(cfg, ledger=None), host)
    with caplog.at_level(logging.INFO):
        tick(dog, host, 2 * HOUR_S)
    assert host.left == []
    assert events(caplog).count("main_loop_stalled") == 1


def test_recovering_clears_the_record_of_the_last_stall(
    cfg: WatchdogConfig, host: Host, caplog: pytest.LogCaptureFixture
) -> None:
    dog = make(replace(cfg, ledger=None), host)
    with caplog.at_level(logging.INFO):
        tick(dog, host, 2000)
        dog.beat()
        dog.check()
        tick(dog, host, 1000)
    assert events(caplog).count("main_loop_stalled") == 2
    assert events(caplog).count("main_loop_recovered") == 1


# ---------------------------------------------------------------- 现场
async def test_scene_names_the_stages_threads_and_waiting_tasks(
    cfg: WatchdogConfig, caplog: pytest.LogCaptureFixture
) -> None:
    host = Host()
    dog = Watchdog(cfg, clock=host, monotonic=host.monotonic, leave=host.left.append)
    never = asyncio.Event()

    async def inner() -> None:
        await never.wait()

    async def stuck_round() -> None:
        await inner()

    release = threading.Event()
    helper = threading.Thread(target=release.wait, name="helper-7", daemon=True)
    helper.start()
    waiting = asyncio.create_task(stuck_round(), name="scheduler")
    await asyncio.sleep(0)
    dog.attach_loop()
    dog.mark("collect")
    host.run(3)
    dog.mark("compute")
    with caplog.at_level(logging.INFO):
        await asyncio.to_thread(tick, dog, host, 1800)
    waiting.cancel()
    release.set()
    assert host.left == [EXIT_STALLED]
    scene = ctx_of(caplog, "main_loop_stalled")
    assert scene["stalled_s"] == 1803
    assert scene["limit_s"] == 1800
    assert scene["rounds"] == 0
    assert [item["stage"] for item in scene["last_stages"]] == ["collect", "compute"]
    assert scene["last_stages"][1]["ago_s"] == 1800
    assert any("wait" in line for line in scene["threads"]["helper-7"])
    chain = " → ".join(scene["tasks"]["scheduler"])
    assert "stuck_round" in chain
    assert "inner" in chain
    assert str(Path(__file__).parent) not in json.dumps(scene), "只写模块名，不带本机路径"


def test_stages_are_bounded(cfg: WatchdogConfig) -> None:
    host = Host()
    dog = make(cfg, host)
    for n in range(100):
        dog.mark(f"s{n}")
    assert [item["stage"] for item in dog.scene()["last_stages"]] == [
        f"s{n}" for n in range(92, 100)
    ]


def test_a_blocked_log_cannot_prevent_the_exit(
    cfg: WatchdogConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """标准错误的管道没人读时，写日志会一直等下去——那正是卡死的原因之一，不能把看门狗也拖住。"""
    blocked = threading.Event()

    class Stuck(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            blocked.wait(20)

    monkeypatch.setattr("common.watchdog._REPORT_LIMIT_S", 0.05)
    logger = logging.getLogger("common.watchdog")
    handler = Stuck()
    logger.addHandler(handler)
    host = Host()
    dog = make(replace(cfg, startup_s=0), host)
    try:
        began = time.monotonic()
        tick(dog, host, 900)
        assert time.monotonic() - began < 5
    finally:
        blocked.set()
        logger.removeHandler(handler)
    assert host.left == [EXIT_STALLED]


def test_a_loop_that_recovers_while_the_scene_is_written_is_left_alone(
    cfg: WatchdogConfig, ledger: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = Host()
    dog = make(cfg, host)
    real = dog.scene

    def slow_scene() -> dict[str, Any]:
        dog.beat()
        return real()

    monkeypatch.setattr(dog, "scene", slow_scene)
    tick(dog, host, 1800)
    assert host.left == []
    assert not ledger.exists(), "没退出就不占名额"


def test_a_stop_that_arrives_while_the_scene_is_written_wins(
    cfg: WatchdogConfig, ledger: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """写现场的几秒里收到停机信号：循环显然还活着，按正常停机收尾，不能中途硬退出。"""
    host = Host()
    dog = make(cfg, host)
    real = dog.scene

    def scene_then_stop() -> dict[str, Any]:
        dog.stop()
        return real()

    monkeypatch.setattr(dog, "scene", scene_then_stop)
    tick(dog, host, 1800)
    assert host.left == []
    assert not ledger.exists(), "没退出就不占名额"


# ---------------------------------------------------------------- 线程的起停
@pytest.fixture
def quick(cfg: WatchdogConfig) -> WatchdogConfig:
    return replace(cfg, stall_s=0.3, startup_s=0.3, poll_s=0.02)


def _wait_for(condition: Any, seconds: float = 5) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False


def test_runs_in_its_own_thread_and_stops_cleanly(quick: WatchdogConfig) -> None:
    left: list[int] = []
    dog = Watchdog(quick, leave=left.append)
    with dog:
        assert _wait_for(lambda: left)
    count = len(left)
    time.sleep(0.1)
    assert len(left) == count, "停下之后不再检查"
    assert not [t for t in threading.enumerate() if t.name == "watchdog"]
    dog.stop()  # 可重复调用


def test_zero_switches_it_off(quick: WatchdogConfig, caplog: pytest.LogCaptureFixture) -> None:
    left: list[int] = []
    with (
        caplog.at_level(logging.INFO),
        Watchdog(replace(quick, stall_s=0), leave=left.append) as dog,
    ):
        assert not [t for t in threading.enumerate() if t.name == "watchdog"]
        dog.beat()
        dog.mark("x")
    assert left == []
    assert "watchdog_off" in events(caplog)


def test_a_failing_check_does_not_kill_the_thread(
    quick: WatchdogConfig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    dog = Watchdog(quick, leave=lambda code: None)
    calls: list[int] = []

    def broken() -> None:
        calls.append(1)
        raise RuntimeError("意外")

    monkeypatch.setattr(dog, "check", broken)
    with dog:
        assert _wait_for(lambda: len(calls) >= 2)
    assert "watchdog_check_failed" in events(caplog)


# ---------------------------------------------------------------- 真的卡死
_APP = """
import asyncio, sys, time
from dataclasses import replace
from pathlib import Path
from common.logging import configure
from common.watchdog import Watchdog, WatchdogConfig

configure("demo")
cfg = WatchdogConfig(stall_s=0.5, ledger=Path(sys.argv[1]), startup_s=0.5, poll_s=0.05)

async def block_the_loop():
    while True:
        sum(range(1000))          # 纯同步代码：循环再也不转，信号处理也不会执行

async def wait_forever():
    await asyncio.Event().wait()  # 循环还在转，但这一轮永远走不完

async def main():
    with Watchdog(cfg) as dog:
        for _ in range(3):
            await asyncio.sleep(0.05)
            dog.beat()
        dog.mark("collect")
        await {"block": block_the_loop, "wait": wait_forever}[sys.argv[2]]()

asyncio.run(main())
"""


@pytest.fixture
def app(ledger: Path) -> Iterator[Any]:
    procs: list[subprocess.Popen[str]] = []

    def start(kind: str) -> subprocess.Popen[str]:
        proc = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", _APP, str(ledger), kind], stderr=subprocess.PIPE, text=True
        )
        procs.append(proc)
        return proc

    yield start
    for proc in procs:
        if proc.poll() is None:
            proc.kill()
        proc.communicate()


@pytest.mark.parametrize("kind", ["block", "wait"])
def test_a_really_stuck_process_exits_with_the_scene(kind: str, app: Any, ledger: Path) -> None:
    proc = app(kind)
    _, err = proc.communicate(timeout=20)
    assert proc.returncode == EXIT_STALLED
    records = [json.loads(line) for line in err.splitlines()]
    scene = next(r for r in records if r["event"] == "main_loop_stalled")
    assert scene["level"] == "error"
    assert scene["rounds"] == 3
    assert scene["last_stages"][-1]["stage"] == "collect"
    where = scene["threads"]["MainThread"] + [
        line for stack in scene["tasks"].values() for line in stack
    ]
    expected = "block_the_loop" if kind == "block" else "wait_forever"
    assert any(expected in line for line in where)
    assert records[-1]["event"] == "watchdog_exiting"
    assert records[-1]["exit_code"] == EXIT_STALLED
    assert len(json.loads(ledger.read_text())["exits_ms"]) == 1


def test_the_fourth_time_within_an_hour_it_stays(app: Any, ledger: Path) -> None:
    for _ in range(3):
        proc = app("wait")
        proc.communicate(timeout=20)
        assert proc.returncode == EXIT_STALLED
    proc = app("wait")
    with pytest.raises(subprocess.TimeoutExpired):
        proc.wait(timeout=1.5)
    assert len(json.loads(ledger.read_text())["exits_ms"]) == 3


# ---------------------------------------------------------------- 按服务配置装配
def test_service_watchdog_follows_the_configuration(tmp_path: Path) -> None:
    status = tmp_path / "market.status.json"
    dog = service_watchdog(900, cycle_s=600, status_path=status)
    assert dog.cfg.stall_s == 1800
    assert dog.cfg.ledger == tmp_path / "market.status.json.watchdog"
    assert dog.cfg.startup_s == 1800
    assert service_watchdog(0, cycle_s=60, status_path=status).cfg.stall_s == 0
    assert service_watchdog(900, cycle_s=60, status_path=None).cfg.ledger is None
