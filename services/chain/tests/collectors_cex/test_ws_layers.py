"""WS 会话与传输：心跳、空闲超时、退避、准备失败、异常统一。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import replace
from typing import Any

import pytest
from websockets.exceptions import ConnectionClosedError, InvalidURI

from chain.collectors.cex import ws_transport
from chain.collectors.cex.ws_session import (
    WsClosed,
    WsMessage,
    WsOpened,
    WsSession,
    WsTick,
    pump,
)
from chain.collectors.cex.ws_transport import (
    WsConfig,
    WsTransportError,
    backoff_delay,
    websockets_connect,
)
from chain.testing import ManualClock, make_settings
from netkit import CollectorError

from .ws_support import FAST, Drop, FakeConn, FakeConnect, Msg


def _session(connect: FakeConnect, config: WsConfig = FAST, **kwargs: Any) -> WsSession:
    return WsSession(
        url="wss://x.test",
        connect=connect,
        config=config,
        clock=ManualClock(1_000),
        source="test",
        **kwargs,
    )


async def _collect(session: WsSession, count: int) -> list[object]:
    events: list[object] = []
    async with asyncio.timeout(3), aclosing(session.events()) as iterator:
        async for event in iterator:
            events.append(event)
            if len(events) == count:
                break
    return events


async def test_open_message_close_reopen() -> None:
    clock = ManualClock(1_000)
    connect = FakeConnect(clock, [FakeConn(clock, [Msg("a"), Drop("bye")]), FakeConn(clock)])
    events = await _collect(_session(connect, subscribe=("sub",)), 4)
    assert [type(e) for e in events] == [WsOpened, WsMessage, WsClosed, WsOpened]
    closed = events[2]
    assert isinstance(closed, WsClosed)
    assert (closed.reason, closed.last_rx_ms) == ("连接已断开: bye", 1_000)
    assert connect.conns[0].sent == ["sub"]


async def test_idle_connection_is_dropped_and_heartbeat_sent() -> None:
    clock = ManualClock(1_000)
    connect = FakeConnect(clock)
    # 两个时限拉开 50 倍：机器忙到卡顿几百毫秒时，断开之前也发得出两次心跳
    config = replace(FAST, heartbeat_interval_s=0.01, idle_timeout_s=0.5)
    events = await _collect(_session(connect, config, heartbeat="ping"), 2)
    closed = events[1]
    assert isinstance(closed, WsClosed)
    assert "未收到报文" in closed.reason
    assert closed.last_rx_ms is None
    assert connect.conns[0].sent.count("ping") >= 2


async def test_prepare_and_subscribe_failures_back_off() -> None:
    clock = ManualClock(1_000)
    tries: list[int] = []

    async def prepare() -> None:
        tries.append(1)
        if len(tries) == 1:
            raise CollectorError("面值查询失败")

    broken = FakeConn(clock)
    broken.send_error = "reset"
    connect = FakeConnect(clock, [broken])
    events = await _collect(_session(connect, prepare=prepare, subscribe=("s",)), 3)
    assert [type(e) for e in events] == [WsClosed, WsClosed, WsOpened]
    assert broken.closed


async def test_backoff_resets_only_after_stable_connection() -> None:
    clock = ManualClock(1_000)
    now = [0.0]
    conns = [FakeConn(clock, [Msg("a"), Drop()]) for _ in range(3)]
    session = _session(FakeConnect(clock, conns), monotonic=lambda: now[0])
    seen: list[int] = []
    async with asyncio.timeout(3), aclosing(session.events()) as events:
        async for event in events:
            if isinstance(event, WsMessage):
                session.confirm()
                if len(seen) == 2:
                    now[0] += 60
            if isinstance(event, WsClosed):
                seen.append(session._attempt)
                if len(seen) == 3:
                    break
    assert seen == [0, 1, 0]


async def test_fail_and_close() -> None:
    clock = ManualClock(1_000)
    session = _session(FakeConnect(clock, [FakeConn(clock, [Msg("a")])]))
    reasons: list[str] = []
    async with asyncio.timeout(3), aclosing(session.events()) as events:
        async for event in events:
            if isinstance(event, WsMessage):
                await session.fail("订阅被拒")
            elif isinstance(event, WsClosed):
                reasons.append(event.reason)
                await session.aclose()
    assert reasons == ["订阅被拒"]
    assert session.closed


async def test_pump_ticks_and_propagates_bugs() -> None:
    clock = ManualClock(1_000)
    session = _session(FakeConnect(clock))
    async with asyncio.timeout(30), aclosing(pump(session, clock, tick_s=0.005)) as events:
        kinds = [type(await anext(events))]
        while kinds[-1] is WsTick:  # 机器慢时，连上之前可能先滴答几下
            kinds.append(type(await anext(events)))
        kinds = [kinds[-1], *[type(await anext(events)) for _ in range(2)]]
    assert kinds == [WsOpened, WsTick, WsTick]

    async def explode() -> None:
        raise KeyError("程序错误")

    async def drain() -> list[object]:
        source: AsyncIterator[object] = pump(
            _session(FakeConnect(clock), prepare=explode), clock, tick_s=0.005
        )
        return [event async for event in source]

    with pytest.raises(KeyError):
        await drain()


def test_config_from_settings() -> None:
    settings = make_settings(ws_ping_interval_s=20.0, ws_ping_timeout_s=15.0)
    assert WsConfig.from_settings(settings, app_heartbeat=True).idle_timeout_s == 35
    assert WsConfig.from_settings(settings, app_heartbeat=False).idle_timeout_s == 15
    for bad in ({"tick_s": 0}, {"reconnect_base_s": -1}, {"reconnect_jitter": 2}):
        with pytest.raises(ValueError, match=r"WS 时间参数|jitter"):
            WsConfig(**bad)  # type: ignore[arg-type]


def test_backoff_delay_is_capped() -> None:
    config = WsConfig(reconnect_base_s=1, reconnect_max_s=10, reconnect_jitter=0.2)
    assert backoff_delay(0, config, rand=0.5) == 1
    assert backoff_delay(2, config, rand=0.0) == pytest.approx(3.2)
    assert backoff_delay(50, config, rand=0.99) == 10


class _Lib:
    """`websockets` 连接的替身。"""

    def __init__(self, inbox: list[object]) -> None:
        self.inbox = inbox
        self.fail_send = False

    async def recv(self) -> object:
        item = self.inbox.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def send(self, _text: str) -> None:
        if self.fail_send:
            raise ConnectionClosedError(None, None)

    async def close(self) -> None:
        raise OSError("already gone")


async def test_transport_adapts_library(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    lib = _Lib(["text", b"bytes", ConnectionClosedError(None, None)])

    async def fake_connect(url: str, **kwargs: Any) -> _Lib:
        seen.update(kwargs, url=url)
        return lib

    monkeypatch.setattr(ws_transport, "connect", fake_connect)
    conn = await websockets_connect(WsConfig(proxy="http://proxy.test:1"))("wss://x.test")
    assert (seen["url"], seen["proxy"], seen["ping_interval"]) == (
        "wss://x.test",
        "http://proxy.test:1",
        None,
    )
    assert [await conn.recv(), await conn.recv()] == ["text", "bytes"]
    with pytest.raises(WsTransportError, match="连接已断开"):
        await conn.recv()
    await conn.send("ok")
    lib.fail_send = True
    with pytest.raises(WsTransportError, match="发送失败"):
        await conn.send("x")
    await conn.close()  # 关闭时的网络错误不外抛


async def test_transport_wraps_connect_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    async def refuse(_url: str, **_kwargs: Any) -> None:
        raise InvalidURI("x", "bad")

    monkeypatch.setattr(ws_transport, "connect", refuse)
    with pytest.raises(WsTransportError, match="连接失败"):
        await websockets_connect(FAST)("wss://x.test")


async def test_proxy_credentials_are_not_in_the_error() -> None:
    """只有用户名的代理地址会被 websockets 拒绝，它的异常文本里有完整地址。"""
    connect = websockets_connect(WsConfig(proxy="http://SECRET-TOKEN@127.0.0.1:9"))
    with pytest.raises(WsTransportError, match="InvalidProxy") as info:
        await connect("wss://example.test/ws")
    assert "SECRET" not in str(info.value)
