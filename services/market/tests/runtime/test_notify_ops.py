"""推送的运行时外壳：后台任务崩了 / 卡住 / 关不掉都不影响别人；`notify-test` 命令。"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import pytest

from contract import SentinelEvent
from market.config import Settings
from market.notify import selftest
from market.runtime import cli
from market.runtime.notify_ops import NotifyRunner, notify_test
from market.runtime.testing import ManualClock
from netkit.health import SourceHealth

from .conftest import NOW_MS, RELAY, SECRET
from .test_p2_runner import event


class FakeDispatcher:
    """调度器的替身：`run()` 按剧本崩溃 / 退出 / 挂着；`aclose()` 可以卡住或抛异常。"""

    def __init__(self, script: Sequence[str] = (), *, close: str = "ok") -> None:
        self.script = list(script)
        self.close = close
        self.runs = 0
        self.closed = 0
        self.queued: list[SentinelEvent] = []
        self.hanging = asyncio.Event()

    def submit(self, events: Sequence[SentinelEvent]) -> int:
        self.queued.extend(events)
        return len(events)

    def health(self) -> tuple[SourceHealth, ...]:
        if self.close == "raise":
            raise RuntimeError("健康条目取不到")
        return (SourceHealth("notify.telegram", ok=False, error="推送连续失败 2 轮：HTTP 503"),)

    async def run(self) -> None:
        self.runs += 1
        step = self.script.pop(0) if self.script else "hang"
        if step == "crash":
            raise RuntimeError("推送循环崩了")
        if step == "exit":
            return
        self.hanging.set()
        await asyncio.Event().wait()  # 卡住：一条也不往外发

    async def aclose(self) -> None:
        self.closed += 1
        if self.close == "hang":
            await asyncio.Event().wait()
        if self.close == "crash":
            raise RuntimeError("关不掉")


async def test_runner_restarts_the_dispatcher_after_a_crash_or_an_exit() -> None:
    dispatcher = FakeDispatcher(["crash", "exit"])
    naps: list[float] = []

    async def nap(seconds: float) -> None:
        naps.append(seconds)

    runner = NotifyRunner(dispatcher, restart_s=7.0, close_s=1.0, sleep=nap)
    task = asyncio.ensure_future(runner.run())
    await asyncio.wait_for(dispatcher.hanging.wait(), 5)
    assert dispatcher.runs == 3  # 崩一次、自己退出一次，第三次起来了
    assert naps == [7.0, 7.0]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_a_stuck_dispatcher_blocks_neither_submit_nor_shutdown() -> None:
    dispatcher = FakeDispatcher(close="hang")
    runner = NotifyRunner(dispatcher, restart_s=1.0, close_s=0.05)
    task = asyncio.ensure_future(runner.run())
    await asyncio.wait_for(dispatcher.hanging.wait(), 5)

    assert runner.submit([event("box_breakout:a", NOW_MS)]) == 1  # 入队照常立即返回
    assert len(dispatcher.queued) == 1
    await asyncio.wait_for(runner.aclose(), 5)  # 收尾卡住：到点放弃，不拖住停机
    assert dispatcher.closed == 1

    dispatcher.close = "crash"
    await runner.aclose()  # 收尾抛异常：只记日志
    assert dispatcher.closed == 2
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@dataclass(frozen=True)
class Report:
    channel: str
    ok: bool
    detail: str


@pytest.fixture
def env(clean_env: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv("RELAY_INGEST_URL", RELAY)
    return clean_env


async def test_notify_test_delegates_to_the_channel_selftest(
    env: pytest.MonkeyPatch, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, int | None]] = []

    async def fake(settings: Settings, channel: str, *, now_ms: int | None = None) -> Any:
        seen.append((channel, now_ms))
        return Report(channel, channel == "feishu", f"{channel} 的结果")

    monkeypatch.setattr(selftest, "run_notify_test", fake)
    clock = ManualClock(NOW_MS)
    delivered = await notify_test(Settings(), "feishu", clock)
    refused = await notify_test(Settings(), "wecom", clock)
    assert (delivered.ok, refused.ok) == (True, False)
    assert seen == [("feishu", NOW_MS), ("wecom", NOW_MS)]


def test_notify_test_command_reports_through_the_exit_code(
    env: pytest.MonkeyPatch, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def fake(settings: Settings, channel: str, *, now_ms: int | None = None) -> Any:
        return Report(channel, channel == "telegram", f"{channel}：测试结果")

    monkeypatch.setattr(selftest, "run_notify_test", fake)
    assert cli.main(["notify-test", "--channel", "telegram"]) == cli.EXIT_OK
    assert "telegram：测试结果" in capsys.readouterr().out
    assert cli.main(["notify-test", "--channel", "wecom"]) == cli.EXIT_FAILED


def test_notify_test_on_an_unconfigured_channel_fails_without_sending(
    env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """没配任何渠道时走真实的自检入口：它不发任何请求，只说明缺什么。"""
    assert cli.main(["notify-test", "--channel", "feishu"]) == cli.EXIT_FAILED
    assert capsys.readouterr().out.strip()


def test_runner_passes_channel_health_through_and_never_raises() -> None:
    """推送不通要能在数据健康里看到（评审 S-02）；取健康条目出错不许影响主循环。"""
    healthy = NotifyRunner(FakeDispatcher(), restart_s=1.0, close_s=1.0)
    (entry,) = healthy.health()
    assert (entry.source, entry.ok) == ("notify.telegram", False)
    broken = NotifyRunner(FakeDispatcher(close="raise"), restart_s=1.0, close_s=1.0)
    assert broken.health() == ()
