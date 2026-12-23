"""调度器的边角：库与渠道出错时不退出、内存去重兜底、立即发送、关闭与排空、重新启动。"""

from __future__ import annotations

import asyncio
import logging

import pytest

from contract import SentinelEvent
from market.domain_p2 import Delivery
from market.notify.dispatcher import Dispatcher
from market.notify.types import SendResult

from .fakes import (
    FAKE_TG_URL,
    T0,
    FakeChannel,
    FakeSleep,
    FakeStore,
    assert_no_secrets,
    events_named,
    log_dump,
    make_dispatcher,
    make_event,
    rules_cfg,
    running,
    until,
)

RETRYABLE = SendResult(ok=False, retryable=True, status=503, error="HTTP 503")


def _events(n: int) -> list[SentinelEvent]:
    return [make_event(f"rule:{i}", ts_ms=T0 + i) for i in range(n)]


class _BrokenClose(FakeChannel):
    async def aclose(self) -> None:
        await super().aclose()
        raise RuntimeError(f"close failed {FAKE_TG_URL}")


# ---------------------------------------------------------------- 出错也不退出
async def test_a_channel_that_raises_does_not_stop_the_loop(
    caplog: pytest.LogCaptureFixture,
) -> None:
    channel = FakeChannel(script=[RuntimeError(f"boom {FAKE_TG_URL}")])
    store = FakeStore()
    dispatcher = make_dispatcher([channel], store)
    broken, fine = _events(2)
    dispatcher.submit([broken, fine])
    async with running(dispatcher):
        await until(lambda: len(store.rows) == 2)
    assert store.rows[(broken.id, "telegram")].status == "failed"
    assert store.rows[(broken.id, "telegram")].error == "渠道异常: RuntimeError"
    assert store.status(fine, "telegram") == "sent"
    assert_no_secrets(log_dump(caplog), *(d.error for d in store.rows.values()))


async def test_transient_store_errors_are_retried_and_the_event_still_goes_once() -> None:
    channel, store, sleep = FakeChannel(), FakeStore(), FakeSleep()
    store.fail_reads, store.fail_writes = 2, 1
    dispatcher = make_dispatcher([channel], store, sleep=sleep)
    (event,) = _events(1)
    dispatcher.submit([event])
    async with running(dispatcher):
        await until(lambda: bool(store.rows))
    assert channel.sent == [event.id]
    assert store.status(event, "telegram") == "sent"
    assert sleep.calls == [1.0, 2.0, 1.0]  # 读重试两次、写重试一次，都按同一套退避


async def test_when_dedup_cannot_be_checked_the_event_is_not_sent(
    caplog: pytest.LogCaptureFixture,
) -> None:
    channel, store = FakeChannel(), FakeStore()
    store.fail_reads = 4  # 首次 + 3 次重试全失败
    dispatcher = make_dispatcher([channel], store)
    unknown, later = _events(2)
    dispatcher.submit([unknown, later])
    async with running(dispatcher):
        await until(lambda: bool(store.rows))
    assert channel.sent == [later.id]  # 查不了重的那条没发；库恢复后下一条照常
    assert store.status(unknown, "telegram") is None
    (failure,) = events_named(caplog, "notify_dedup_unavailable")
    assert (failure["event_id"], failure["decision"]) == (unknown.id, "not_sent")


async def test_memory_keeps_an_event_from_resending_when_recording_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    channel, store = FakeChannel(), FakeStore()
    store.fail_writes = 4
    dispatcher = make_dispatcher([channel], store)
    (event,) = _events(1)
    marker = make_event("marker")
    async with running(dispatcher):
        dispatcher.submit([event])
        await until(lambda: bool(events_named(caplog, "notify_record_failed")))
        dispatcher.submit([event, marker])  # 库里没有它的记录，只能靠内存认出来
        await until(lambda: store.status(marker, "telegram") == "sent")
    assert channel.sent == [event.id, marker.id]
    assert store.status(event, "telegram") is None
    (lost,) = events_named(caplog, "notify_record_failed")
    assert (lost["event_id"], lost["status"], lost["attempts"]) == (event.id, "sent", 1)


async def test_an_unexpected_error_in_the_worker_is_logged_and_survived(
    caplog: pytest.LogCaptureFixture,
) -> None:
    channel, store = FakeChannel(), FakeStore()
    calls = 0

    def flaky_now() -> int:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("时钟坏了")
        return T0

    dispatcher = Dispatcher(
        [channel], store.as_store(), rules_cfg(), "info", now_ms=flaky_now, sleep=FakeSleep()
    )
    dispatcher.submit(_events(2))
    async with running(dispatcher):
        await until(lambda: len(store.rows) == 1)
    assert len(channel.sent) == 2  # 第一条发出去了但记账时出错；循环没退出，第二条照常
    assert events_named(caplog, "notify_worker_error")


# ---------------------------------------------------------------- 立即发送
async def test_send_now_bypasses_queue_filters_and_dedup() -> None:
    event = make_event(severity="info")  # 门槛是 alert，按队列走会被过滤
    store = FakeStore([Delivery(event.id, "telegram", "sent", 1, T0)])
    channel, sleep = FakeChannel(script=[RETRYABLE]), FakeSleep()
    dispatcher = make_dispatcher([channel], store, floor="alert", sleep=sleep)
    assert await dispatcher.send_now(event, "telegram") is True
    assert channel.sent == [event.id, event.id]  # 含一次重试
    assert sleep.calls == [1.0]
    assert len(store.rows) == 1  # 不写投递记录


async def test_send_now_reports_failure_and_rejects_unknown_channels() -> None:
    channel = FakeChannel(script=[RETRYABLE] * 9)
    dispatcher = make_dispatcher([channel], cfg=rules_cfg(retries=1))
    assert await dispatcher.send_now(make_event(), "telegram") is False
    assert len(channel.sent) == 2
    with pytest.raises(KeyError, match="渠道未配置"):
        await dispatcher.send_now(make_event(), "wecom")


# ---------------------------------------------------------------- 关闭
async def test_aclose_flushes_the_queue_then_closes_channels() -> None:
    telegram, feishu, store = FakeChannel("telegram"), FakeChannel("feishu"), FakeStore()
    dispatcher = make_dispatcher([telegram, feishu], store)
    events = _events(3)
    task = asyncio.create_task(dispatcher.run())
    await asyncio.sleep(0)
    dispatcher.submit(events)
    await dispatcher.aclose()
    assert telegram.sent == feishu.sent == [e.id for e in events]
    assert len(store.rows) == 6
    assert (telegram.closed, feishu.closed) == (1, 1)
    assert dispatcher.submit(_events(1)) == 0  # 关闭后不再接收
    await dispatcher.aclose()  # 可重复调用
    assert (telegram.closed, feishu.closed) == (1, 1)
    await asyncio.sleep(0.01)
    assert not task.done()  # run() 按约定只因取消而结束，看护方不会把它当成意外退出
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()


async def test_aclose_without_run_still_sends_what_is_queued() -> None:
    channel, store = FakeChannel(), FakeStore()
    dispatcher = make_dispatcher([channel], store)
    events = _events(2)
    dispatcher.submit(events)
    await dispatcher.aclose()
    assert channel.sent == [e.id for e in events]
    assert channel.closed == 1


async def test_aclose_gives_up_after_the_timeout_and_says_what_was_left(
    caplog: pytest.LogCaptureFixture,
) -> None:
    gate = asyncio.Event()  # 永远不放行
    stuck, healthy, store = FakeChannel("telegram", gate=gate), FakeChannel("feishu"), FakeStore()
    dispatcher = make_dispatcher([stuck, healthy], store, rules_cfg(timeout_s=0.05))
    task = asyncio.create_task(dispatcher.run())
    await asyncio.sleep(0)
    dispatcher.submit(_events(3))
    await asyncio.wait_for(dispatcher.aclose(), 2)
    assert len(healthy.sent) == 3  # 没卡的渠道发完了
    assert len(stuck.sent) == 1
    (incomplete,) = events_named(caplog, "notify_drain_incomplete")
    assert incomplete["channels"] == ["notify-telegram"]
    assert incomplete["queued"] == {"telegram": 2, "feishu": 0}
    assert (stuck.closed, healthy.closed) == (1, 1)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_one_channel_failing_to_close_does_not_keep_others_open(
    caplog: pytest.LogCaptureFixture,
) -> None:
    broken, fine = _BrokenClose("telegram"), FakeChannel("feishu")
    dispatcher = make_dispatcher([broken, fine])
    await dispatcher.aclose()
    assert (broken.closed, fine.closed) == (1, 1)
    (failure,) = events_named(caplog, "notify_channel_close_failed")
    assert failure == {"channel": "telegram", "error": "RuntimeError"}
    assert_no_secrets(log_dump(caplog))


async def test_channels_are_closed_even_if_aclose_itself_is_cancelled() -> None:
    gate = asyncio.Event()
    stuck = FakeChannel(gate=gate)
    dispatcher = make_dispatcher([stuck], cfg=rules_cfg(timeout_s=30.0))
    dispatcher.submit(_events(1))
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(dispatcher.aclose(), 0.05)  # 调用方等不及了
    assert stuck.closed == 1


async def test_run_started_during_or_after_close_never_adds_a_second_consumer() -> None:
    gate = asyncio.Event()
    channel, store = FakeChannel(gate=gate), FakeStore()
    dispatcher = make_dispatcher([channel], store, rules_cfg(timeout_s=5.0))
    events = _events(3)
    dispatcher.submit(events)
    closing = asyncio.create_task(dispatcher.aclose())  # 没有 run() 在跑：aclose 自己起任务来发
    late = asyncio.create_task(dispatcher.run())  # 紧跟着才启动的 run()
    await until(lambda: len(channel.sent) == 1)
    await asyncio.sleep(0.01)
    assert len(channel.sent) == 1  # 正在关闭：run() 不另起一套任务，只有 aclose 的那个在取队列
    gate.set()
    await closing
    assert channel.sent == [e.id for e in events]  # 每条只发一次
    assert not late.done()
    late.cancel()
    await asyncio.gather(late, return_exceptions=True)


# ---------------------------------------------------------------- 重新启动 run()
async def test_run_can_be_restarted_and_continues_with_what_is_queued() -> None:
    gate = asyncio.Event()
    channel, store = FakeChannel(gate=gate), FakeStore()
    dispatcher = make_dispatcher([channel], store)
    events = _events(3)
    dispatcher.submit(events)
    async with running(dispatcher):
        await until(lambda: len(channel.sent) == 1)  # 第一条卡在发送中
    gate.set()
    async with running(dispatcher):
        await until(lambda: len(store.rows) == 2)
    assert channel.sent == [e.id for e in events]  # 被打断的那条不重发，其余继续


async def test_two_runs_at_once_are_refused() -> None:
    dispatcher = make_dispatcher([FakeChannel()])
    async with running(dispatcher):
        await asyncio.sleep(0)
        with pytest.raises(RuntimeError, match="已经在运行"):
            await dispatcher.run()


async def test_lifecycle_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    dispatcher = make_dispatcher([FakeChannel("telegram"), FakeChannel("wecom")])
    async with running(dispatcher):
        await asyncio.sleep(0)
    (started,) = events_named(caplog, "notify_dispatcher_started")
    assert started["channels"] == ["telegram", "wecom"]
    assert (started["queue_max"], started["retries"]) == (200, 3)
    assert events_named(caplog, "notify_dispatcher_stopped")
