"""传输层：配置校验与导出、退避计算、`websockets` 适配（替换掉真实建连，不连网）。"""

from __future__ import annotations

from typing import Any

import pytest
from websockets.exceptions import ConnectionClosedError, InvalidURI

from common.clock import FixedClock
from market.collectors.cex import transport_ws
from market.collectors.cex.transport_ws import (
    AUX_GROUP,
    WsConfig,
    WsTransportError,
    aux_http_client,
    backoff_delay,
    websockets_connect,
)
from market.config import Settings


def _settings(**overrides: Any) -> Settings:
    return Settings.model_validate({"RELAY_INGEST_SECRET": "unit-test-secret", **overrides})


def test_config_rejects_non_positive_timeouts_and_bad_jitter() -> None:
    with pytest.raises(ValueError, match="必须为正"):
        WsConfig(idle_timeout_s=0)
    with pytest.raises(ValueError, match="必须为正"):
        WsConfig(tick_s=-1)
    with pytest.raises(ValueError, match="reconnect_jitter"):
        WsConfig(reconnect_jitter=1.5)


def test_config_from_settings_maps_heartbeat_idle_and_backoff(
    clean_env: pytest.MonkeyPatch,
) -> None:
    settings = _settings(
        MARKET_HTTP_PROXY="socks5://127.0.0.1:1080",
        MARKET_WS_PING_INTERVAL_S="15",
        MARKET_WS_PING_TIMEOUT_S="10",
        MARKET_WS_RECONNECT_MAX_S="12",
        MARKET_HTTP_BACKOFF_BASE_S="0.25",
    )
    with_beat = WsConfig.from_settings(settings, app_heartbeat=True)
    without = WsConfig.from_settings(settings, app_heartbeat=False)

    assert with_beat.proxy == "socks5://127.0.0.1:1080"
    assert with_beat.heartbeat_interval_s == 15
    assert with_beat.idle_timeout_s == 25  # 心跳间隔 + 等应答的时限
    assert without.idle_timeout_s == 10
    assert with_beat.reconnect_max_s == 12
    assert with_beat.reconnect_base_s == 0.25
    assert with_beat.open_timeout_s == settings.ws_open_timeout_s


def test_backoff_grows_exponentially_and_is_capped() -> None:
    config = WsConfig(reconnect_base_s=1.0, reconnect_max_s=30.0, reconnect_jitter=0.0)
    delays = [backoff_delay(attempt, config, rand=0.5) for attempt in range(7)]
    assert delays == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0]
    assert backoff_delay(10_000, config, rand=0.5) == 30.0  # 大指数不溢出


def test_backoff_jitter_spreads_around_the_base_but_never_exceeds_the_cap() -> None:
    config = WsConfig(reconnect_base_s=1.0, reconnect_max_s=30.0, reconnect_jitter=0.2)
    assert backoff_delay(2, config, rand=0.0) == pytest.approx(3.2)
    assert backoff_delay(2, config, rand=1.0) == pytest.approx(4.8)
    assert backoff_delay(9, config, rand=1.0) == 30.0


class _StubLibConn:
    """`websockets` 连接的最小替身。"""

    def __init__(self, incoming: list[object]) -> None:
        self.incoming = incoming
        self.sent: list[str] = []
        self.closed = 0
        self.fail_send = False
        self.fail_close = False

    async def recv(self) -> object:
        item = self.incoming.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def send(self, text: str) -> None:
        if self.fail_send:
            raise ConnectionClosedError(None, None)
        self.sent.append(text)

    async def close(self) -> None:
        self.closed += 1
        if self.fail_close:
            raise OSError("broken pipe")


async def test_websockets_adapter_passes_options_and_normalises_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lib_conn = _StubLibConn(["text", b"bytes", ConnectionClosedError(None, None)])
    seen: dict[str, Any] = {}

    async def _fake_connect(url: str, **kwargs: Any) -> _StubLibConn:
        seen.update(kwargs, url=url)
        return lib_conn

    monkeypatch.setattr(transport_ws, "connect", _fake_connect)
    config = WsConfig(proxy="http://127.0.0.1:8080", open_timeout_s=3.0, user_agent="ut/1")

    conn = await websockets_connect(config)("wss://example.test/ws")

    assert seen["url"] == "wss://example.test/ws"
    assert seen["proxy"] == "http://127.0.0.1:8080"
    assert seen["open_timeout"] == 3.0
    assert seen["ping_interval"] is None  # 协议级 ping 关闭，判活交给会话层
    assert seen["user_agent_header"] == "ut/1"
    assert await conn.recv() == "text"
    assert await conn.recv() == "bytes"
    with pytest.raises(WsTransportError, match="连接已断开: ConnectionClosedError"):
        await conn.recv()
    await conn.send("hello")
    assert lib_conn.sent == ["hello"]
    lib_conn.fail_send = True
    with pytest.raises(WsTransportError, match="发送失败"):
        await conn.send("again")
    lib_conn.fail_close = True
    await conn.close()  # 关闭失败只记日志
    assert lib_conn.closed == 1


@pytest.mark.parametrize(
    "error",
    [OSError("network unreachable"), TimeoutError(), InvalidURI("bad", "no scheme")],
)
async def test_websockets_connect_wraps_open_failures(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    async def _boom(url: str, **kwargs: Any) -> object:
        raise error

    monkeypatch.setattr(transport_ws, "connect", _boom)
    with pytest.raises(WsTransportError, match=f"连接失败: {type(error).__name__}"):
        await websockets_connect(WsConfig())("wss://example.test/ws")


async def test_aux_http_client_uses_the_venue_limit_and_reports_health(
    clean_env: pytest.MonkeyPatch,
) -> None:
    http = aux_http_client(
        _settings(), FixedClock(1_797_658_920_000), venue="okx", source="okx.ws.instruments"
    )
    try:
        health = http.health()
        assert health.source == "okx.ws.instruments"
        assert health.ok is False  # 还没发过请求
        assert AUX_GROUP == "public"
    finally:
        await http.aclose()


async def test_proxy_credentials_are_not_in_the_error() -> None:
    """只有用户名的代理地址会被 websockets 拒绝，它的异常文本里有完整地址。"""
    connect = websockets_connect(WsConfig(proxy="http://SECRET-TOKEN@127.0.0.1:9"))
    with pytest.raises(WsTransportError, match="InvalidProxy") as info:
        await connect("wss://example.test/ws")
    assert "SECRET" not in str(info.value)
