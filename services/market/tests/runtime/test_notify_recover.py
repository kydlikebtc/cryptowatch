"""评审 S-05：事件落了库却没进推送队列（停机落在两步之间、收尾超时）——重启后补上。"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

import pytest

from contract import SentinelEvent, sentinel_event_id
from market.domain_p2 import Delivery
from market.runtime.notify_ops import NotifyRunner, undelivered_events
from market.storage.repo import MarketRepo
from netkit.health import SourceHealth

NOW = 1_797_600_000_000
MIN = 60_000


def _event(key: str, ts_ms: int) -> SentinelEvent:
    return SentinelEvent(
        id=sentinel_event_id(key, ts_ms), ts_ms=ts_ms, cat="structure", rule_id="box_breakout",
        rule_version="sentinel-rules-v1", dir=1, severity="alert", price=1.0, title="标题",
        lines=("一行",), context=None, kv=(), dedup_key=key,
    )  # fmt: skip


def test_undelivered_events_are_the_recent_unrecorded_non_backfilled_ones(repo: MarketRepo) -> None:
    old = _event("old", NOW - 40 * MIN)  # 过了时效：不补
    done = _event("done", NOW - 9 * MIN)  # 两个渠道都处理过
    half = _event("half", NOW - 8 * MIN)  # 只有一个渠道处理过
    none = _event("none", NOW - 7 * MIN)  # 一个都没有
    hist = _event("hist", NOW - 6 * MIN)  # 补算期的历史事件：只落库不外推
    repo.insert_sentinel_events([old, done, half, none, hist])
    repo.mark_events_backfilled([hist.id])
    for event, channel in ((done, "telegram"), (done, "feishu"), (half, "telegram")):
        repo.record_delivery(Delivery(event.id, channel, "sent", 1, NOW))
    got = undelivered_events(repo, ("telegram", "feishu"), now_ms=NOW, window_ms=30 * MIN)
    assert [e.dedup_key for e in got] == ["half", "none"]
    assert undelivered_events(repo, (), now_ms=NOW, window_ms=30 * MIN) == ()


class _Dispatcher:
    def __init__(self) -> None:
        self.submitted: list[str] = []
        self.started = asyncio.Event()

    def submit(self, events: Sequence[SentinelEvent]) -> int:
        self.submitted.extend(e.id for e in events)
        return len(events)

    async def run(self) -> None:
        self.started.set()
        await asyncio.Event().wait()

    async def aclose(self) -> None:
        return None

    def health(self) -> tuple[SourceHealth, ...]:
        return ()


async def test_runner_resubmits_what_was_left_undelivered_before_serving() -> None:
    dispatcher, event = _Dispatcher(), _event("left", NOW)
    runner = NotifyRunner(dispatcher, restart_s=1.0, close_s=1.0, recover=lambda: (event,))
    task = asyncio.create_task(runner.run())
    await asyncio.wait_for(dispatcher.started.wait(), 2)
    assert dispatcher.submitted == [event.id]
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_a_failing_recovery_scan_does_not_stop_the_runner(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken() -> Sequence[SentinelEvent]:
        raise RuntimeError("库读不出来")

    dispatcher = _Dispatcher()
    runner = NotifyRunner(dispatcher, restart_s=1.0, close_s=1.0, recover=broken)
    task = asyncio.create_task(runner.run())
    await asyncio.wait_for(dispatcher.started.wait(), 2)
    assert dispatcher.submitted == []
    assert "notify_recover_failed" in caplog.text
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
