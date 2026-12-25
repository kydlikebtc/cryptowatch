"""看门狗接进常驻主循环：卡死会退出，外网全断不会；状态文件带上内存与发布次数。

判断逻辑（休眠、门槛、次数上限）在 `common` 的测试里；这里只验证接线，所以门槛缩到一两秒。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from common.watchdog import EXIT_STALLED, Watchdog, WatchdogConfig
from market.config import Settings
from market.runtime import cli
from market.runtime.status import write_status
from market.runtime.testing import ManualClock
from market.runtime.tuning import Tuning

from .conftest import RELAY, SECRET, CalcSpy, Relay, Venues

TUNING = Tuning(catchup_max_min=30, backfill_chunk_min=360, stream_restart_s=0.01, p2_enabled=False)


@pytest.fixture
def status(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "market.status.json"
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv("RELAY_INGEST_URL", RELAY)
    clean_env.setenv("MARKET_DB_URL", f"sqlite:///{tmp_path / 'market.db'}")
    clean_env.setenv("MARKET_STATUS_PATH", str(path))
    clean_env.setenv("MARKET_BACKFILL_DAYS", "1")
    clean_env.setenv("MARKET_INTERVAL_S", "1")
    clean_env.setenv("MARKET_PUBLISH_RETRIES", "0")
    return path


@dataclass
class Kennel:
    """替换装配函数：记下传进来的参数，交出一只反应很快、不会真的结束进程的看门狗。"""

    stall_s: float
    left: list[int] = field(default_factory=list)
    asked: list[dict[str, Any]] = field(default_factory=list)
    dogs: list[Watchdog] = field(default_factory=list)

    def __call__(self, configured_s: float, *, cycle_s: float, status_path: Path) -> Watchdog:
        self.asked.append({"configured_s": configured_s, "cycle_s": cycle_s, "path": status_path})
        cfg = WatchdogConfig(
            stall_s=self.stall_s, startup_s=self.stall_s, poll_s=0.05,
            ledger=status_path.with_name("ledger"),
        )  # fmt: skip
        self.dogs.append(Watchdog(cfg, leave=self.left.append))
        return self.dogs[-1]


async def _until(condition: Callable[[], object], seconds: float = 10) -> None:
    async with asyncio.timeout(seconds):
        while not condition():  # noqa: ASYNC110 条件在别的线程里变，没有事件可等
            await asyncio.sleep(0.02)


async def test_a_blocked_loop_leaves_with_the_last_stage_on_record(
    status: Path, venues: Venues, clock: ManualClock, relay: Relay, calcs: CalcSpy,
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """落完状态文件之后的同步代码把事件循环堵死：看门狗照样能发现。

    走到堵住的那一步才把门槛调低，并一直堵到看门狗动手：机器再慢，也不会在前面几步就先触发。
    """
    kennel, stop, rounds = Kennel(stall_s=600), asyncio.Event(), []
    monkeypatch.setattr(cli, "service_watchdog", kennel)

    def block(path: Path, value: Any) -> bool:
        rounds.append(1)
        if len(rounds) == 1:
            dog = kennel.dogs[0]
            dog.cfg = replace(dog.cfg, stall_s=0.2, startup_s=0.2)
            deadline = time.monotonic() + 10
            while not kennel.left and time.monotonic() < deadline:
                time.sleep(0.02)
        return write_status(path, value)

    monkeypatch.setattr("market.runtime.cycle.write_status", block)
    caplog.set_level(logging.INFO)
    task = asyncio.ensure_future(
        cli.serve(Settings(), forever=True, clock=clock, stop=stop, sources=venues.sources(),
                  tuning=TUNING)
    )  # fmt: skip
    await _until(lambda: kennel.left, seconds=60)
    stop.set()
    assert await asyncio.wait_for(task, timeout=10) == cli.EXIT_OK
    assert kennel.left == [EXIT_STALLED]
    assert kennel.asked == [{"configured_s": 900, "cycle_s": 1, "path": status}]
    scene = next(r.__dict__["ctx"] for r in caplog.records if r.getMessage() == "main_loop_stalled")
    assert scene["last_stages"][-1]["stage"] == "prune"
    assert any("test_watchdog_wiring" in line for line in scene["threads"]["MainThread"])


async def test_losing_the_network_is_not_a_stall(
    status: Path, venues: Venues, clock: ManualClock, relay: Relay, calcs: CalcSpy,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """所有数据源都采不到、中继也连不上：每一轮都失败，但一轮轮还在走。"""
    kennel, stop = Kennel(stall_s=30.0), asyncio.Event()
    monkeypatch.setattr(cli, "service_watchdog", kennel)
    relay.status = 503
    everything = {name for name in dir(venues.binance) if name.startswith("fetch_")}
    for venue in vars(venues).values():
        venue.fail = everything | {n for n in dir(venue) if n.startswith("fetch_")}
    task = asyncio.ensure_future(
        cli.serve(Settings(), forever=True, clock=clock, stop=stop, sources=venues.sources(),
                  tuning=replace(TUNING, backfill_max_failures=1))
    )  # fmt: skip
    await _until(lambda: kennel.dogs and kennel.dogs[0].scene()["rounds"] >= 5, seconds=60)
    stop.set()
    assert await asyncio.wait_for(task, timeout=10) == cli.EXIT_OK
    assert kennel.left == []


def test_status_file_reports_memory_and_publish_counts(
    status: Path, venues: Venues, clock: ManualClock, relay: Relay, calcs: CalcSpy
) -> None:
    # 整轮预算按主周期算，1 秒的周期在机器忙时不够，会有块按设计被跳过
    settings = Settings().model_copy(update={"interval_s": 60})
    code = asyncio.run(
        cli.serve(settings, forever=False, clock=clock, sources=venues.sources(), tuning=TUNING)
    )
    data = json.loads(status.read_text(encoding="utf-8"))
    assert code == cli.EXIT_OK
    assert data["publish_ok_1h"] == len(data["blocks"]) == 6
    assert (data["publish_retry_1h"], data["publish_gave_up_1h"]) == (0, 0)
    assert 10 < data["rss_mb"] < 4096, "单位是 MB"
    assert data["rss_peak_mb"] >= data["rss_mb"] * 0.95
