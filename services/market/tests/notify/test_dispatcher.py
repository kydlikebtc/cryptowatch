"""调度器主流程：入队即返回、逐渠道投递、过滤、重试、有界队列、渠道互不拖累、只投递一次。"""

from __future__ import annotations

import asyncio
import logging

import pytest

from contract import SentinelEvent
from market.domain_p2 import Delivery
from market.notify.types import SendResult
from market.sentinel.types import ChannelCfg

from .fakes import (
    T0,
    FakeChannel,
    FakeSleep,
    FakeStore,
    events_named,
    make_dispatcher,
    make_event,
    rules_cfg,
    running,
    until,
)

NOW = T0 + 5_000
RETRYABLE = SendResult(ok=False, retryable=True, status=503, error="HTTP 503")
FATAL = SendResult(ok=False, retryable=False, status=403, error="HTTP 403 Forbidden")


def _events(n: int) -> list[SentinelEvent]:
    return [make_event(f"rule:{i}", ts_ms=T0 + i) for i in range(n)]


async def test_submit_only_enqueues_and_run_delivers_to_every_channel() -> None:
    telegram, feishu, store = FakeChannel("telegram"), FakeChannel("feishu"), FakeStore()
    dispatcher = make_dispatcher([telegram, feishu], store)
    first, second = _events(2)
    assert dispatcher.submit([first, second]) == 2
    assert (telegram.sent, feishu.sent, store.rows) == ([], [], {})  # 还没人消费：submit 不做 IO
    async with running(dispatcher):
        await until(lambda: len(store.rows) == 4)
    assert telegram.sent == feishu.sent == [first.id, second.id]  # 每个渠道内保持提交顺序
    assert store.rows[(first.id, "telegram")] == Delivery(first.id, "telegram", "sent", 1, NOW)
    assert {d.status for d in store.rows.values()} == {"sent"}


async def test_without_channels_nothing_is_queued_and_run_just_idles() -> None:
    dispatcher = make_dispatcher([])
    assert dispatcher.submit(_events(3)) == 0
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(dispatcher.run(), 0.05)  # 一直等到被取消
    await dispatcher.aclose()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(dispatcher.run(), 0.05)  # 关闭之后也一样：只因取消而结束


async def test_duplicate_channel_names_are_rejected() -> None:
    with pytest.raises(ValueError, match="渠道名重复"):
        make_dispatcher([FakeChannel("telegram"), FakeChannel("telegram")])


async def test_events_are_filtered_per_channel_and_recorded_as_skipped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    cfg = rules_cfg(channels={"telegram": ChannelCfg(min_severity="alert", cats=("structure",))})
    telegram, feishu, store = FakeChannel("telegram"), FakeChannel("feishu"), FakeStore()
    dispatcher = make_dispatcher([telegram, feishu], store, cfg, floor="warn")
    info = make_event("a", severity="info")
    warn_market = make_event("b", severity="warn", cat="market", rule_id="price_spike")
    alert_structure = make_event("c", severity="alert")
    health = make_event("d", severity="alert", cat="system", rule_id="data_health")
    dispatcher.submit([info, warn_market, alert_structure, health])
    async with running(dispatcher):
        await until(lambda: len(store.rows) == 8)
    assert telegram.sent == [alert_structure.id]  # 只要 alert 且只要结构类
    assert feishu.sent == [warn_market.id, alert_structure.id]  # 默认门槛 warn、类别不限
    assert store.rows[(info.id, "feishu")] == Delivery(info.id, "feishu", "skipped", 0, NOW)
    assert store.status(warn_market, "telegram") == "skipped"
    assert store.status(health, "telegram") == store.status(health, "feishu") == "skipped"
    reasons = {
        (s["channel"], s["event_id"]): s["reason"] for s in events_named(caplog, "notify_skipped")
    }
    assert reasons[("feishu", info.id)] == "severity"
    assert reasons[("telegram", warn_market.id)] == "severity"
    assert reasons[("feishu", health.id)] == "rule_notify_off"


async def test_retryable_failures_are_retried_with_backoff_until_sent() -> None:
    channel, store, sleep = FakeChannel(script=[RETRYABLE, RETRYABLE]), FakeStore(), FakeSleep()
    dispatcher = make_dispatcher([channel], store, sleep=sleep)
    (event,) = _events(1)
    dispatcher.submit([event])
    async with running(dispatcher):
        await until(lambda: bool(store.rows))
    assert store.rows[(event.id, "telegram")] == Delivery(event.id, "telegram", "sent", 3, NOW)
    assert sleep.calls == [1.0, 2.0]


async def test_exhausted_retries_on_a_stale_event_are_final_and_the_next_still_goes() -> None:
    """事件已经过了时效（`redeliver_window_s`）：重试用完就记 failed，不再拖着（还新鲜的见
    `test_redelivery.py`）。"""
    channel = FakeChannel(script=[RETRYABLE] * 4)
    store, sleep = FakeStore(), FakeSleep()
    later = T0 + 3_600_000
    dispatcher = make_dispatcher([channel], store, sleep=sleep, now_ms=later)
    doomed, fine = _events(2)
    dispatcher.submit([doomed, fine])
    async with running(dispatcher):
        await until(lambda: len(store.rows) == 2)
    assert store.rows[(doomed.id, "telegram")] == Delivery(
        doomed.id, "telegram", "failed", 4, later, "HTTP 503"
    )
    assert store.status(fine, "telegram") == "sent"
    assert sleep.calls == [1.0, 2.0, 4.0]


async def test_non_retryable_failure_is_recorded_without_retrying() -> None:
    channel, store, sleep = FakeChannel(script=[FATAL]), FakeStore(), FakeSleep()
    dispatcher = make_dispatcher([channel], store, sleep=sleep)
    (event,) = _events(1)
    dispatcher.submit([event])
    async with running(dispatcher):
        await until(lambda: bool(store.rows))
    assert store.rows[(event.id, "telegram")] == Delivery(
        event.id, "telegram", "failed", 1, NOW, "HTTP 403 Forbidden"
    )
    assert (sleep.calls, len(channel.sent)) == ([], 1)


async def test_rate_limit_waits_for_retry_after() -> None:
    limited = SendResult(ok=False, retryable=True, status=429, error="HTTP 429", retry_after_s=7.0)
    channel, store, sleep = FakeChannel(script=[limited]), FakeStore(), FakeSleep()
    dispatcher = make_dispatcher([channel], store, sleep=sleep)
    dispatcher.submit(_events(1))
    async with running(dispatcher):
        await until(lambda: bool(store.rows))
    assert sleep.calls == [7.0]  # 不是自己算的 1 秒
    assert next(iter(store.rows.values())).attempts == 2


async def test_queue_is_bounded_and_drops_the_oldest_with_a_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    telegram, feishu, store = FakeChannel("telegram"), FakeChannel("feishu"), FakeStore()
    dispatcher = make_dispatcher([telegram, feishu], store, rules_cfg(queue_max=3))
    events = _events(5)
    assert dispatcher.submit(events[:4]) == 4
    assert dispatcher.submit(events[4:]) == 1
    dropped = events_named(caplog, "notify_queue_overflow")
    assert [(d["channel"], d["dropped_event_id"]) for d in dropped] == [
        ("telegram", events[0].id),
        ("feishu", events[0].id),
        ("telegram", events[1].id),
        ("feishu", events[1].id),
    ]
    assert all(d["queue_max"] == 3 for d in dropped)
    async with running(dispatcher):
        await until(lambda: len(store.rows) == 6)
    assert telegram.sent == feishu.sent == [e.id for e in events[2:]]  # 留下的是最新的三条


async def test_a_stuck_channel_blocks_neither_the_caller_nor_other_channels() -> None:
    gate = asyncio.Event()
    stuck, healthy, store = FakeChannel("telegram", gate=gate), FakeChannel("feishu"), FakeStore()
    dispatcher = make_dispatcher([stuck, healthy], store)
    events = _events(3)
    async with running(dispatcher):
        assert dispatcher.submit(events) == 3  # 同步返回，哪怕有渠道正卡着
        await until(lambda: len(healthy.sent) == 3 and len(store.rows) == 3)
        assert stuck.sent == [events[0].id]  # 卡在第一条上
        assert {channel for _, channel in store.rows} == {"feishu"}
        assert dispatcher.submit(_events(1)) == 1  # 卡住期间照样收新事件
        gate.set()
        await until(lambda: len(store.rows) == 6)
    assert stuck.sent == [e.id for e in events]


async def test_the_same_event_is_delivered_once_per_channel() -> None:
    telegram, feishu, store = FakeChannel("telegram"), FakeChannel("feishu"), FakeStore()
    dispatcher = make_dispatcher([telegram, feishu], store)
    (event,) = _events(1)
    async with running(dispatcher):
        dispatcher.submit([event, event])
        await until(lambda: len(store.rows) == 2)
        dispatcher.submit([event])
        marker = make_event("marker")
        dispatcher.submit([marker])
        await until(lambda: len(store.rows) == 4)  # marker 处理完，说明前面那条重复的也走过了
    assert telegram.sent == feishu.sent == [event.id, marker.id]


@pytest.mark.parametrize("status", ["sent", "failed", "skipped"])
async def test_a_restart_does_not_resend_what_the_store_already_has(status: str) -> None:
    (event,) = _events(1)
    before = Delivery(event.id, "telegram", status, 1, T0)  # type: ignore[arg-type]
    store = FakeStore([before])
    telegram, feishu = FakeChannel("telegram"), FakeChannel("feishu")
    dispatcher = make_dispatcher([telegram, feishu], store)  # 新进程：内存里什么都不记得
    dispatcher.submit([event])
    async with running(dispatcher):
        await until(lambda: len(store.rows) == 2)
    assert telegram.sent == []  # 上次已处理过（不论结果）
    assert feishu.sent == [event.id]  # 这个渠道上次没处理到：补发
    assert store.rows[(event.id, "telegram")] is before  # 旧记录原样留着
