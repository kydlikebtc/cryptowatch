"""会话层：订阅、心跳、空闲超时、退避重连、上层判定失败与优雅关闭（假传输，不连网）。"""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from market.collectors.cex.session_ws import (
    WsClosed,
    WsEvent,
    WsMessage,
    WsOpened,
    WsSession,
    WsTick,
    pump,
)
from market.collectors.cex.transport_ws import WsConnection, WsTransportError
from netkit import ExchangeApiError

from .fakes import FAST, Drop, FakeConn, FakeConnect, ManualClock, Msg

T0 = 1_797_658_920_000
URL = "wss://example.test/ws"


def _session(connect: FakeConnect, clock: ManualClock, **kwargs: object) -> WsSession:
    options: dict[str, object] = {
        "url": URL,
        "connect": connect,
        "config": FAST,
        "clock": clock,
        "source": "test.ws",
        "rng": lambda: 0.5,
    }
    options.update(kwargs)
    return WsSession(**options)  # type: ignore[arg-type]


async def _take(session: WsSession, count: int) -> list[WsEvent]:
    """收集前 `count` 个事件后关闭会话。"""
    events: list[WsEvent] = []
    async with asyncio.timeout(2):
        async for event in session.events():
            events.append(event)
            if len(events) == count:
                await session.aclose()
    return events


async def test_subscribes_then_yields_messages_stamped_with_receive_time() -> None:
    clock = ManualClock(T0)
    conn = FakeConn(clock, [Msg("a", T0 + 100), Msg("b", T0 + 250)])
    connect = FakeConnect(clock, [conn])
    session = _session(connect, clock, subscribe=("sub-1", "sub-2"))

    events = await _take(session, 3)

    assert connect.urls == [URL]
    assert conn.sent == ["sub-1", "sub-2"]
    assert events == [WsOpened(T0), WsMessage("a", T0 + 100), WsMessage("b", T0 + 250)]
    assert conn.closed
    assert session.closed


async def test_reconnects_and_resubscribes_after_the_connection_drops() -> None:
    clock = ManualClock(T0)
    first = FakeConn(clock, [Msg("a", T0 + 100), Drop("reset by peer", T0 + 5_000)])
    second = FakeConn(clock, [Msg("b", T0 + 6_000)])
    connect = FakeConnect(clock, [first, second])
    session = _session(connect, clock, subscribe=("sub",))

    events = await _take(session, 5)

    assert events[2] == WsClosed("连接已断开: reset by peer", T0 + 100, T0 + 5_000)
    assert isinstance(events[3], WsOpened)
    assert events[4] == WsMessage("b", T0 + 6_000)
    assert first.sent == ["sub"]
    assert second.sent == ["sub"]


async def test_connect_failures_are_reported_and_retried() -> None:
    clock = ManualClock(T0)
    good = FakeConn(clock, [Msg("ok", T0 + 1)])
    connect = FakeConnect(
        clock, [WsTransportError("连接失败: OSError: unreachable"), TimeoutError(), good]
    )
    session = _session(connect, clock)

    events = await _take(session, 4)

    assert events[0] == WsClosed("连接失败: 连接失败: OSError: unreachable", None, T0)
    assert isinstance(events[1], WsClosed)
    assert events[1].last_rx_ms is None
    assert isinstance(events[2], WsOpened)
    assert len(connect.urls) == 3


async def test_prepare_runs_before_each_connect_and_its_failure_counts_as_connect_failure() -> None:
    clock = ManualClock(T0)
    calls: list[int] = []

    async def _prepare() -> None:
        calls.append(len(calls))
        if len(calls) == 1:
            raise ExchangeApiError("instruments 返回错误", path="/x", code="50011")

    connect = FakeConnect(clock, [FakeConn(clock, [Msg("ok")])])
    session = _session(connect, clock, prepare=_prepare)

    events = await _take(session, 3)

    assert isinstance(events[0], WsClosed)
    assert "instruments 返回错误" in events[0].reason
    assert isinstance(events[1], WsOpened)
    assert calls == [0, 1]
    assert len(connect.urls) == 1  # 准备失败时不建连


async def test_subscribe_send_failure_drops_the_connection_and_retries() -> None:
    clock = ManualClock(T0)
    broken = FakeConn(clock)
    broken.send_error = "broken pipe"
    good = FakeConn(clock, [Msg("ok")])
    session = _session(FakeConnect(clock, [broken, good]), clock, subscribe=("sub",))

    events = await _take(session, 3)

    assert isinstance(events[0], WsClosed)
    assert "发送失败" in events[0].reason
    assert broken.closed
    assert good.sent == ["sub"]


async def test_hung_handshake_times_out() -> None:
    clock = ManualClock(T0)
    release = asyncio.Event()
    attempts = 0

    async def _connect(url: str) -> WsConnection:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            await release.wait()
        return FakeConn(clock, [Msg("ok")])

    session = WsSession(
        url=URL,
        connect=_connect,
        config=replace(FAST, open_timeout_s=0.02),
        clock=clock,
        source="test.ws",
    )
    events = await _take(session, 3)

    assert isinstance(events[0], WsClosed)
    assert events[0].reason.startswith("连接失败")
    assert events[2] == WsMessage("ok", T0)


async def test_sends_application_heartbeats_while_the_connection_is_quiet() -> None:
    clock = ManualClock(T0)
    conn = FakeConn(clock)
    # 两个时限拉开 50 倍：机器忙到卡顿几百毫秒时，断开之前也发得出三次心跳
    config = replace(FAST, heartbeat_interval_s=0.01, idle_timeout_s=0.5)
    session = WsSession(
        url=URL,
        connect=FakeConnect(clock, [conn]),
        config=config,
        clock=clock,
        source="test.ws",
        heartbeat="ping",
    )

    events = await _take(session, 2)  # WsOpened，随后因为一直没有应答而空闲超时

    assert conn.sent.count("ping") >= 3
    assert events[1] == WsClosed("超过 0.5 秒未收到报文", None, T0)
    assert conn.closed


async def test_no_heartbeat_is_sent_when_the_venue_does_not_need_one() -> None:
    clock = ManualClock(T0)
    conn = FakeConn(clock)
    config = replace(FAST, heartbeat_interval_s=0.005, idle_timeout_s=0.04)
    session = WsSession(
        url=URL, connect=FakeConnect(clock, [conn]), config=config, clock=clock, source="t.ws"
    )
    events = await _take(session, 2)
    assert conn.sent == []
    assert isinstance(events[1], WsClosed)


async def test_heartbeat_send_failure_drops_the_connection() -> None:
    clock = ManualClock(T0)
    conn = FakeConn(clock)
    config = replace(FAST, heartbeat_interval_s=0.01)
    session = WsSession(
        url=URL,
        connect=FakeConnect(clock, [conn]),
        config=config,
        clock=clock,
        source="test.ws",
        heartbeat="ping",
    )
    events: list[WsEvent] = []
    async with asyncio.timeout(2):
        async for event in session.events():
            events.append(event)
            if isinstance(event, WsOpened) and len(events) == 1:
                conn.send_error = "broken pipe"
            if len(events) == 2:
                await session.aclose()
    assert isinstance(events[1], WsClosed)
    assert "发送失败" in events[1].reason


async def test_fail_drops_the_connection_with_the_callers_reason() -> None:
    clock = ManualClock(T0)
    first = FakeConn(clock, [Msg("rejected", T0 + 10)])
    connect = FakeConnect(clock, [first, FakeConn(clock, [Msg("ok", T0 + 20)])])
    session = _session(connect, clock)
    events: list[WsEvent] = []

    async with asyncio.timeout(2):
        async for event in session.events():
            events.append(event)
            if event == WsMessage("rejected", T0 + 10):
                await session.fail("订阅被拒: 60012")
            if len(events) == 5:
                await session.aclose()

    assert events[2] == WsClosed("订阅被拒: 60012", T0 + 10, T0 + 10)
    assert events[4] == WsMessage("ok", T0 + 20)
    assert first.closed


async def _attempts_with_lifetimes(lifetime_s: float, *, confirm: bool = True) -> list[int]:
    """三条立刻断开的连接后，接两条「收到首包（可确认）→ 存活 `lifetime_s` → 断开」的连接。"""
    clock = ManualClock(T0)
    mono = [0.0]
    drops = [FakeConn(clock, [Drop()]) for _ in range(3)]
    tail = [FakeConn(clock, [Msg("ok"), Drop()]) for _ in range(3)]
    session = WsSession(
        url=URL,
        connect=FakeConnect(clock, [*drops, *tail]),
        config=replace(FAST, reconnect_max_s=0.004),
        clock=clock,
        source="test.ws",
        monotonic=lambda: mono[0],
    )
    attempts: list[int] = []
    original = session._backoff

    async def _spy(reason: str) -> None:
        attempts.append(session._attempt)
        await original(reason)

    session._backoff = _spy  # type: ignore[method-assign]
    async with asyncio.timeout(2):
        async for event in session.events():
            if isinstance(event, WsMessage):
                if confirm:
                    session.confirm()
                mono[0] += lifetime_s  # 这条连接在断开前又活了这么久
            if len(attempts) == 6:
                await session.aclose()
    return attempts


async def test_backoff_resets_only_after_a_confirmed_connection_stayed_up() -> None:
    """确认可用且存活满 `reconnect_max_s` 的连接断开后，退避才从头算。"""
    assert await _attempts_with_lifetimes(0.004) == [0, 1, 2, 0, 0, 0]


async def test_backoff_keeps_growing_when_confirmed_connections_die_right_away() -> None:
    """R-5：每次都能建连并收到首包、随即被掐断时，不能以最小间隔无限重连。"""
    assert await _attempts_with_lifetimes(0.0039) == [0, 1, 2, 3, 4, 5]


async def test_backoff_keeps_growing_for_long_lived_but_unconfirmed_connections() -> None:
    assert await _attempts_with_lifetimes(10.0, confirm=False) == [0, 1, 2, 3, 4, 5]


async def test_aclose_interrupts_the_backoff_wait() -> None:
    clock = ManualClock(T0)
    config = replace(FAST, reconnect_base_s=30.0, reconnect_max_s=30.0)
    session = WsSession(
        url=URL,
        connect=FakeConnect(clock, [WsTransportError("连接失败: refused")]),
        config=config,
        clock=clock,
        source="test.ws",
    )
    events: list[WsEvent] = []

    async def _consume() -> None:
        async for event in session.events():
            events.append(event)

    task = asyncio.create_task(_consume())
    await asyncio.sleep(0.02)
    await session.aclose()
    await asyncio.wait_for(task, 1)
    await session.aclose()  # 可重复调用

    assert len(events) == 1
    assert isinstance(events[0], WsClosed)


async def test_pump_emits_ticks_while_idle_and_ends_after_close() -> None:
    clock = ManualClock(T0)
    conn = FakeConn(clock, [Msg("a", T0 + 1)])
    session = _session(FakeConnect(clock, [conn]), clock)
    events: list[WsEvent] = []

    message = WsMessage("a", T0 + 1)
    async with asyncio.timeout(30):
        async for event in pump(session, clock, tick_s=0.005):
            events.append(event)
            # 机器慢时，消息之前也可能先滴答几下，所以只数消息之后的
            if message in events and events[events.index(message) :].count(WsTick(T0 + 1)) == 3:
                await session.aclose()

    assert [e for e in events if not isinstance(e, WsTick)] == [WsOpened(T0), message]
    assert conn.closed


async def test_pump_cancels_the_session_when_the_consumer_stops_early() -> None:
    clock = ManualClock(T0)
    conn = FakeConn(clock, [Msg("a")])
    session = _session(FakeConnect(clock, [conn]), clock)
    stream = pump(session, clock, tick_s=0.005)

    async with asyncio.timeout(30):
        while not isinstance(await anext(stream), WsOpened):
            pass  # 机器慢时，连上之前可能先滴答几下
    await stream.aclose()

    assert conn.closed  # 后台任务被取消，连接随之关闭


async def test_pump_surfaces_programming_errors_instead_of_swallowing_them() -> None:
    clock = ManualClock(T0)

    async def _connect(url: str) -> WsConnection:
        raise KeyError("bug")

    session = WsSession(url=URL, connect=_connect, config=FAST, clock=clock, source="test.ws")

    async def _drain() -> None:
        async for _ in pump(session, clock, tick_s=0.005):
            pass

    with pytest.raises(KeyError):
        await asyncio.wait_for(_drain(), 2)
