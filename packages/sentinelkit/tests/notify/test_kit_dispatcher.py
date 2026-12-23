"""调度器：只依赖窄协议；过滤、去重、重试与延后、队列上限、关闭与排空。"""

from __future__ import annotations

import asyncio
import logging

import pytest

from sentinelkit import CHANNEL_NAMES, ChannelCfg, Delivery, DeliveryStore
from sentinelkit.notify.dispatcher import build_test_event, should_send
from sentinelkit.notify.lanes import skip_reason

from ..kit_fakes import T0, engine_cfg, event, events_named, rule_cfg
from .notify_fakes import (
    BUSY,
    REJECTED,
    FakeChannel,
    FakeSleep,
    FakeStore,
    make_dispatcher,
    running,
    until,
)

ANY = ChannelCfg(min_severity=None, cats=None)


def test_fake_store_satisfies_the_narrow_protocol() -> None:
    assert isinstance(FakeStore(), DeliveryStore)
    assert not isinstance(object(), DeliveryStore)


def test_filters_apply_in_a_fixed_order() -> None:
    cfg = engine_cfg(rules={"other_rule": rule_cfg(notify=False)})
    warn = event(severity="warn")
    assert skip_reason(event("other_rule"), ANY, "info", cfg) == "rule_notify_off"
    assert skip_reason(warn, ANY, "alert", cfg) == "severity"
    assert skip_reason(warn, ChannelCfg(min_severity="info", cats=None), "alert", cfg) is None
    only_market = ChannelCfg(min_severity=None, cats=("market",))
    assert skip_reason(warn, only_market, "info", cfg) == "category"
    assert should_send(warn, ANY, "warn", cfg)
    assert should_send(build_test_event(T0, "v"), ANY, "alert", cfg)  # 规则文件里没有的照发


async def test_each_channel_gets_an_event_once_even_across_restarts() -> None:
    first, second = event(key="a"), event(key="b")
    store = FakeStore([Delivery(first.id, "telegram", "sent", 1, T0)])
    channel, other = FakeChannel("telegram"), FakeChannel("feishu")
    dispatcher = make_dispatcher([channel, other], store)
    assert dispatcher.submit([first, second, second]) == 3
    async with running(dispatcher):
        await until(lambda: store.status(second, "feishu") == "sent")
        await until(lambda: store.status(second) == "sent")
    assert channel.sent == ["above_line:b"]
    assert other.sent == ["above_line:a", "above_line:b"]


async def test_skipped_events_are_recorded_with_the_reason(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    store, channel = FakeStore(), FakeChannel()
    dispatcher = make_dispatcher([channel], store, floor="alert")
    low = event(severity="warn")
    dispatcher.submit([low])
    async with running(dispatcher):
        await until(lambda: store.status(low) == "skipped")
    assert channel.sent == []
    assert events_named(caplog, "notify_skipped")[0]["reason"] == "severity"


async def test_retryable_failures_back_off_then_hold_the_lane_while_the_event_is_fresh() -> None:
    cfg = engine_cfg(notify={"retries": 1, "redeliver_window_s": 60})
    store, sleep = FakeStore(), FakeSleep()
    channel = FakeChannel(script=[BUSY, BUSY])
    dispatcher = make_dispatcher([channel], store, cfg, sleep=sleep)
    one = event()
    dispatcher.submit([one])
    async with running(dispatcher):
        await until(lambda: store.status(one) == "sent")
    assert sleep.calls == [1.0, 30.0]  # 一次快速重试，再整条渠道停一会儿
    assert store.rows[(one.id, "telegram")].attempts == 3
    assert dispatcher.health() == ()


async def test_stale_or_permanent_failures_are_final_and_show_in_health() -> None:
    cfg = engine_cfg(notify={"retries": 0, "redeliver_window_s": 1})
    store = FakeStore()
    dispatcher = make_dispatcher([FakeChannel(script=[BUSY, REJECTED])], store, cfg)
    stale, rejected = event(key="a"), event(key="b")
    dispatcher.submit([stale, rejected])
    async with running(dispatcher):
        await until(lambda: store.status(rejected) == "failed")
    assert store.rows[(stale.id, "telegram")].error == "HTTP 503"
    (health,) = dispatcher.health()
    assert (health.source, health.ok) == ("notify.telegram", False)
    assert "推送连续失败 2 轮" in (health.error or "")


async def test_unreadable_store_means_not_sent(caplog: pytest.LogCaptureFixture) -> None:
    cfg = engine_cfg(notify={"retries": 1})
    store, channel = FakeStore(), FakeChannel()
    store.fail_reads = 2
    dispatcher = make_dispatcher([channel], store, cfg)
    dispatcher.submit([event(key="a"), event(key="b")])
    async with running(dispatcher):
        await until(lambda: channel.sent == ["above_line:b"])
    (failure,) = events_named(caplog, "notify_dedup_unavailable")
    assert failure["decision"] == "not_sent"


async def test_record_failure_does_not_resend(caplog: pytest.LogCaptureFixture) -> None:
    cfg = engine_cfg(notify={"retries": 0})
    store, channel = FakeStore(), FakeChannel()
    store.fail_writes = 1
    dispatcher = make_dispatcher([channel], store, cfg)
    one = event()
    dispatcher.submit([one, one])
    async with running(dispatcher):
        await until(lambda: bool(events_named(caplog, "notify_record_failed")))
        await asyncio.sleep(0.01)
    assert channel.sent == ["above_line:k"]


async def test_queue_is_bounded_and_drops_the_oldest(caplog: pytest.LogCaptureFixture) -> None:
    cfg = engine_cfg(notify={"queue_max": 2})
    channel = FakeChannel()
    dispatcher = make_dispatcher([channel], cfg=cfg)
    dispatcher.submit([event(key=k) for k in "abc"])
    await dispatcher.aclose()
    assert channel.sent == ["above_line:b", "above_line:c"]
    assert len(events_named(caplog, "notify_queue_overflow")) == 1


async def test_close_drains_then_refuses_new_events() -> None:
    channel, store = FakeChannel(), FakeStore()
    dispatcher = make_dispatcher([channel], store)
    one = event()
    dispatcher.submit([one])
    await dispatcher.aclose()
    await dispatcher.aclose()
    assert store.status(one) == "sent"
    assert channel.closed == 1
    assert dispatcher.submit([event(key="late")]) == 0


async def test_close_gives_up_after_the_timeout_and_names_what_is_left(
    caplog: pytest.LogCaptureFixture,
) -> None:
    cfg = engine_cfg(notify={"timeout_s": 0.05})
    stuck = FakeChannel(gate=asyncio.Event(), close_error=RuntimeError("关不掉"))
    dispatcher = make_dispatcher([stuck], cfg=cfg)
    one = event()
    dispatcher.submit([one])
    await dispatcher.aclose()
    (incomplete,) = events_named(caplog, "notify_drain_incomplete")
    assert incomplete["event_ids"] == {"telegram": [one.id]}
    assert events_named(caplog, "notify_channel_close_failed")


async def test_event_left_for_restart_when_closing_during_an_outage(
    caplog: pytest.LogCaptureFixture,
) -> None:
    cfg = engine_cfg(notify={"retries": 0, "redeliver_window_s": 60})
    store = FakeStore()
    dispatcher = make_dispatcher([FakeChannel(script=[BUSY])], store, cfg)
    one = event()
    dispatcher.submit([one])
    await dispatcher.aclose()
    assert store.rows == {}  # 没有投递记录：重启后的补发扫描会接手
    (left,) = events_named(caplog, "notify_left_for_restart")
    assert left["event_ids"] == [one.id]


async def test_run_only_ends_by_cancellation_and_never_twice() -> None:
    idle = make_dispatcher([])
    assert idle.submit([event()]) == 0
    async with running(idle) as task:
        await asyncio.sleep(0.01)
        assert not task.done()
    dispatcher = make_dispatcher([FakeChannel()])
    async with running(dispatcher):
        await asyncio.sleep(0.01)
        with pytest.raises(RuntimeError, match="已经在运行"):
            await dispatcher.run()


async def test_send_now_bypasses_filters_and_dedup() -> None:
    channel = FakeChannel(script=[BUSY])
    dispatcher = make_dispatcher([channel], floor="alert")
    assert await dispatcher.send_now(event(severity="info"), "telegram")
    assert len(channel.sent) == 2
    with pytest.raises(KeyError, match="渠道未配置"):
        await dispatcher.send_now(event(), "wecom")


def test_duplicate_channel_names_are_rejected() -> None:
    with pytest.raises(ValueError, match="渠道名重复"):
        make_dispatcher([FakeChannel(), FakeChannel()])
    assert CHANNEL_NAMES == ("telegram", "feishu", "wecom")
