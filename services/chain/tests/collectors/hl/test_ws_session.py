"""会话与传输层：退避、配置换算、异常转换、发送失败。"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest
from websockets.exceptions import ConnectionClosedError

from chain.collectors.hl import ws_transport
from chain.collectors.hl.ws_session import WsClosed, WsMessage, WsOpened, WsSession, pump
from chain.collectors.hl.ws_transport import (
    WsConfig,
    WsTransportError,
    backoff_delay,
    websockets_connect,
)
from chain.testing import NOW_MS, ManualClock, make_settings

from .hl_replay import ACK, DROP, FAST, ScriptedConnection, ScriptedServer


def _session(server: ScriptedServer, config: WsConfig = FAST) -> WsSession:
    return WsSession(
        url="wss://example.test/ws",
        connect=server.connect,
        config=config,
        clock=ManualClock(NOW_MS),
        name="test",
        subscribe=["hello"],
        rng=lambda: 0.5,
    )


async def _until_closed(session: WsSession, count: int) -> list[str]:
    reasons: list[str] = []
    async for event in session.events():
        if isinstance(event, WsMessage):
            session.confirm()
        if isinstance(event, WsClosed):
            reasons.append(event.reason)
            if len(reasons) >= count:
                await session.aclose()
    return reasons


def test_backoff_grows_and_is_capped() -> None:
    config = WsConfig(reconnect_base_s=0.5, reconnect_max_s=30.0, jitter=0.2)
    assert [backoff_delay(i, config, rand=0.5) for i in range(4)] == [0.5, 1.0, 2.0, 4.0]
    assert backoff_delay(0, config, rand=0.0) == pytest.approx(0.4)
    assert backoff_delay(1_000, config, rand=1.0) == 30.0


def test_config_from_settings() -> None:
    settings = make_settings(
        ws_ping_interval_s=15.0, ws_ping_timeout_s=10.0, http_proxy="http://p:1"
    )
    config = WsConfig.from_settings(settings)
    assert (config.heartbeat_s, config.idle_timeout_s) == (15.0, 25.0)
    assert (config.proxy, config.reconnect_max_s) == ("http://p:1", settings.ws_reconnect_max_s)


async def test_backoff_resets_only_after_a_stable_connection() -> None:
    flapping = _session(ScriptedServer(*[[ACK, DROP]] * 3), replace(FAST, reconnect_max_s=0.5))
    await _until_closed(flapping, 3)
    assert flapping._attempt == 3  # 每次都连上又确认过，但存活太短：退避一直在涨

    stable = _session(ScriptedServer([ACK, DROP]), replace(FAST, reconnect_max_s=0.0))
    events = stable.events()
    assert isinstance(await anext(events), WsOpened)
    stable.confirm()
    assert isinstance(await anext(events), WsMessage)
    stable._attempt = 7
    assert isinstance(await anext(events), WsClosed)
    assert stable._attempt == 0
    await events.aclose()


async def test_open_failures_are_reported_as_closed_events() -> None:
    class DeadOnArrival(ScriptedServer):
        async def connect(self, url: str) -> ScriptedConnection:
            connection = ScriptedConnection([])
            await connection.close()
            return connection

    reasons = await _until_closed(_session(DeadOnArrival()), 1)
    assert reasons == ["连接失败: 发送失败: closed"]
    slow = ScriptedServer()

    async def _hang(url: str) -> ScriptedConnection:
        await asyncio.sleep(10)
        raise AssertionError

    slow.connect = _hang  # type: ignore[method-assign]
    timed_out = await _until_closed(_session(slow, replace(FAST, open_timeout_s=0.01)), 1)
    assert timed_out == ["连接失败: TimeoutError"]


async def test_pump_surfaces_program_errors() -> None:
    server = ScriptedServer(RuntimeError("bug"))
    with pytest.raises(RuntimeError, match="bug"):
        async for _ in pump(_session(server), ManualClock(NOW_MS), tick_s=0.01):
            pass


class _FakeClientConnection:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    async def recv(self) -> Any:
        item = self._items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def send(self, text: str) -> None:
        raise ConnectionClosedError(None, None)

    async def close(self) -> None:
        raise OSError("already gone")


async def test_real_transport_converts_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    async def _connect(url: str, **kwargs: Any) -> _FakeClientConnection:
        seen.update(kwargs, url=url)
        return _FakeClientConnection(["text", "字节".encode(), ConnectionClosedError(None, None)])

    monkeypatch.setattr(ws_transport, "connect", _connect)
    conn = await websockets_connect(WsConfig(proxy=None))("wss://example.test/ws")
    assert (seen["proxy"], seen["ping_interval"]) == (None, None)
    assert [await conn.recv(), await conn.recv()] == ["text", "字节"]
    with pytest.raises(WsTransportError, match="连接已断开"):
        await conn.recv()
    with pytest.raises(WsTransportError, match="发送失败"):
        await conn.send("x")
    await conn.close()  # 关闭失败不抛

    async def _refuse(url: str, **kwargs: Any) -> None:
        raise OSError("refused")

    monkeypatch.setattr(ws_transport, "connect", _refuse)
    with pytest.raises(WsTransportError, match="连接失败: OSError: refused"):
        await websockets_connect(WsConfig())("wss://example.test/ws")


async def test_proxy_credentials_are_not_in_the_error() -> None:
    """只有用户名的代理地址会被 websockets 拒绝，它的异常文本里有完整地址。"""
    connect = websockets_connect(WsConfig(proxy="http://SECRET-TOKEN@127.0.0.1:9"))
    with pytest.raises(WsTransportError, match="InvalidProxy") as info:
        await connect("wss://example.test/ws")
    assert "SECRET" not in str(info.value)
