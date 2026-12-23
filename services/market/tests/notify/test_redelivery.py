"""评审 S-02 / S-05 / S-06 / S-07：推送失败不再是「几秒内的终态」。

- 可重试的失败在事件还有时效时不落终态：整条渠道停一会儿再接着发；
- 渠道要求等很久（429 + retry_after）时整条渠道暂停，不消耗单条事件的重试次数；
- 「请求已发出、没等到响应」至多重发一次，记为结果未知，之后不再补发；
- 停机时没发完的事件带着 id 记日志；渠道连续失败能在健康条目里看到。
"""

from __future__ import annotations

import asyncio

import pytest

from contract import SentinelEvent
from market.notify.dispatcher import Dispatcher
from market.notify.retry import pause_s, send_with_retry
from market.notify.types import SendResult

from .fakes import (
    T0,
    FakeChannel,
    FakeStore,
    events_named,
    make_event,
    rules_cfg,
    running,
    until,
)

RETRYABLE = SendResult(ok=False, retryable=True, status=503, error="HTTP 503")
UNKNOWN = SendResult(ok=False, retryable=True, error="结果未知: ReadTimeout", uncertain=True)


class Ticking:
    """会走的假时钟：每次等待都把时间往前拨，重试窗口才有尽头。"""

    def __init__(self, start_ms: int = T0 + 5_000) -> None:
        self.now = start_ms
        self.calls: list[float] = []

    def now_ms(self) -> int:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.calls.append(seconds)
        self.now += int(seconds * 1000)
        await asyncio.sleep(0)


def _dispatcher(
    channel: FakeChannel, store: FakeStore, clock: Ticking, **notify: float
) -> Dispatcher:
    cfg = rules_cfg(channels=None, **notify)
    return Dispatcher(
        [channel], store.as_store(), cfg, "info", now_ms=clock.now_ms, sleep=clock.sleep
    )


def _events(n: int) -> list[SentinelEvent]:
    return [make_event(f"rule:{i}", ts_ms=T0 + i) for i in range(n)]


# ---------------------------------------------------------------- S-02
async def test_a_fresh_event_survives_an_outage_longer_than_the_quick_retries() -> None:
    """网络断了十几秒：四次快速重试用完后不记 failed，渠道停一会儿再发，恢复后照常送达。"""
    channel, store, clock = FakeChannel(script=[RETRYABLE] * 6), FakeStore(), Ticking()
    dispatcher = _dispatcher(channel, store, clock)
    (event,) = _events(1)
    dispatcher.submit([event])
    async with running(dispatcher):
        await until(lambda: bool(store.rows))
    row = store.rows[(event.id, "telegram")]
    assert (row.status, row.attempts) == ("sent", 7)
    assert clock.calls == [1.0, 2.0, 4.0, 30.0, 1.0, 2.0]  # 第四次失败后整条渠道停 30 秒
    assert len(channel.sent) == 7


async def test_nothing_is_recorded_while_the_event_is_still_being_retried(
    caplog: pytest.LogCaptureFixture,
) -> None:
    gate = asyncio.Event()
    channel, store, clock = FakeChannel(script=[RETRYABLE] * 4, gate=gate), FakeStore(), Ticking()
    dispatcher = _dispatcher(channel, store, clock)
    (event,) = _events(1)
    dispatcher.submit([event])
    gate.set()
    async with running(dispatcher):
        await until(lambda: bool(events_named(caplog, "notify_delivery_deferred")))
        (deferred,) = events_named(caplog, "notify_delivery_deferred")[:1]
        assert (deferred["event_id"], deferred["attempts"], deferred["pause_s"]) == (
            event.id,
            4,
            30.0,
        )
        await until(lambda: bool(store.rows))
    assert store.status(event, "telegram") == "sent"


async def test_failure_becomes_final_once_the_event_is_no_longer_worth_sending() -> None:
    """渠道一直不通：重试到事件过了时效（`redeliver_window_s`）才记 failed，后面的事件照常处理。"""
    channel, store, clock = FakeChannel(script=[RETRYABLE] * 12), FakeStore(), Ticking()
    dispatcher = _dispatcher(channel, store, clock, redeliver_window_s=60.0)
    (stale,) = _events(1)
    late = make_event("rule:late", ts_ms=T0 + 200_000)
    dispatcher.submit([stale, late])
    async with running(dispatcher):
        await until(lambda: len(store.rows) == 2)
    row = store.rows[(stale.id, "telegram")]
    # 4 次（7 秒）+ 停 30 秒 + 4 次（7 秒）+ 停 30 秒 → 过了 60 秒的时效，第三轮打满后放弃
    assert (row.status, row.attempts) == ("failed", 12)
    assert row.error == "HTTP 503"
    assert store.status(late, "telegram") == "sent"


async def test_non_retryable_failure_is_still_final_at_once() -> None:
    fatal = SendResult(ok=False, retryable=False, status=403, error="HTTP 403 Forbidden")
    channel, store, clock = FakeChannel(script=[fatal]), FakeStore(), Ticking()
    dispatcher = _dispatcher(channel, store, clock)
    (event,) = _events(1)
    dispatcher.submit([event])
    async with running(dispatcher):
        await until(lambda: bool(store.rows))
    assert (store.status(event, "telegram"), clock.calls) == ("failed", [])


# ---------------------------------------------------------------- S-06
def test_pause_follows_retry_after_within_bounds() -> None:
    rules = rules_cfg().notify  # backoff_max_s 30、pause_max_s 600
    limited = SendResult(ok=False, retryable=True, status=429, retry_after_s=300.0)
    assert pause_s(limited, rules) == 300.0
    assert pause_s(SendResult(ok=False, retryable=True, retry_after_s=86_400.0), rules) == 600.0
    assert pause_s(RETRYABLE, rules) == 30.0  # 渠道没说等多久：按单条退避的上限
    assert pause_s(SendResult(ok=False, retryable=True, retry_after_s=2.0), rules) == 30.0


async def test_long_rate_limit_pauses_the_lane_instead_of_burning_attempts() -> None:
    """429 要求等 300 秒：不在限频期内连打四次，整条渠道等到点再发，后面的事件也不去撞限频。"""
    limited = SendResult(
        ok=False, retryable=True, status=429, error="HTTP 429", retry_after_s=300.0
    )
    channel, store, clock = FakeChannel(script=[limited]), FakeStore(), Ticking()
    dispatcher = _dispatcher(channel, store, clock)
    first, second = _events(2)
    dispatcher.submit([first, second])
    async with running(dispatcher):
        await until(lambda: len(store.rows) == 2)
    assert clock.calls == [300.0]
    assert channel.sent == [first.id, first.id, second.id]  # 限频期内只打了那一次
    assert store.rows[(first.id, "telegram")].attempts == 2


async def test_send_with_retry_hands_a_long_wait_back_to_the_caller() -> None:
    limited = SendResult(ok=False, retryable=True, status=429, retry_after_s=300.0)
    channel, clock = FakeChannel(script=[limited]), Ticking()
    outcome = await send_with_retry(channel, make_event(), rules_cfg().notify, clock.sleep)
    assert (outcome.attempts, outcome.result, clock.calls) == (1, limited, [])


# ---------------------------------------------------------------- S-07
async def test_unknown_outcome_is_resent_at_most_once_and_then_left_alone() -> None:
    """请求发出去了但没等到响应：对方可能已经收到，最多再发一次，记为结果未知，不再补发。"""
    channel, store, clock = FakeChannel(script=[UNKNOWN] * 6), FakeStore(), Ticking()
    dispatcher = _dispatcher(channel, store, clock)
    first, second = _events(2)
    dispatcher.submit([first, second])
    async with running(dispatcher):
        await until(lambda: len(store.rows) == 2)
    row = store.rows[(first.id, "telegram")]
    assert (row.status, row.attempts, row.error) == ("failed", 2, "结果未知: ReadTimeout")
    assert channel.sent.count(first.id) == 2


async def test_unknown_retries_follow_the_rule_file() -> None:
    channel, clock = FakeChannel(script=[UNKNOWN] * 6), Ticking()
    rules = rules_cfg(uncertain_retries=0).notify
    outcome = await send_with_retry(channel, make_event(), rules, clock.sleep)
    assert (outcome.attempts, clock.calls) == (1, [])


# ---------------------------------------------------------------- 健康条目与停机日志
async def test_health_shows_a_channel_that_keeps_failing_and_clears_on_success() -> None:
    paused, resume = asyncio.Event(), asyncio.Event()

    async def sleep(seconds: float) -> None:
        if seconds >= 30:  # 渠道暂停：停在这里，好看清暂停期间的健康条目
            paused.set()
            await resume.wait()
        await asyncio.sleep(0)

    channel, store = FakeChannel(script=[RETRYABLE] * 4), FakeStore()
    dispatcher = Dispatcher(
        [channel], store.as_store(), rules_cfg(), "info", now_ms=lambda: T0 + 5_000, sleep=sleep
    )
    assert dispatcher.health() == ()
    dispatcher.submit(_events(1))
    async with running(dispatcher):
        await asyncio.wait_for(paused.wait(), 2)
        (entry,) = dispatcher.health()
        assert (entry.source, entry.ok, entry.last_ok_ms) == ("notify.telegram", False, None)
        assert entry.error == "推送连续失败 1 轮：HTTP 503"
        resume.set()
        await until(lambda: bool(store.rows))
    assert dispatcher.health() == ()  # 发出去了：恢复


async def test_events_left_behind_at_shutdown_are_named_in_the_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    gate = asyncio.Event()  # 永远不放行
    channel, store = FakeChannel(gate=gate), FakeStore()
    dispatcher = Dispatcher(
        [channel], store.as_store(), rules_cfg(timeout_s=0.05), "info",
        now_ms=lambda: T0 + 5_000, sleep=Ticking().sleep,
    )  # fmt: skip
    task = asyncio.create_task(dispatcher.run())
    await asyncio.sleep(0)
    events = _events(3)
    dispatcher.submit(events)
    await asyncio.wait_for(dispatcher.aclose(), 2)
    (incomplete,) = events_named(caplog, "notify_drain_incomplete")
    assert incomplete["event_ids"] == {"telegram": [e.id for e in events]}  # 含正在发的那条
    assert store.rows == {}  # 没有投递记录：重启后的补发扫描会接手
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_a_deferred_event_is_not_waited_for_during_shutdown(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """停机时渠道正不通：不在收尾里干等暂停，留给重启后的补发扫描。"""
    channel, store, clock = FakeChannel(script=[RETRYABLE] * 40), FakeStore(), Ticking()
    dispatcher = _dispatcher(channel, store, clock)
    (event,) = _events(1)
    dispatcher.submit([event])
    await asyncio.wait_for(dispatcher.aclose(), 2)
    assert store.rows == {}
    assert len(channel.sent) == 4  # 快速重试那一轮打完就收手
    (left,) = events_named(caplog, "notify_left_for_restart")
    assert left["event_ids"] == [event.id]
