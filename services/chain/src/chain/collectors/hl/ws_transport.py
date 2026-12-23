"""WS 传输：连接协议、连接参数与基于 `websockets` 的真实实现。

上层只依赖 `WsConnection` / `WsConnect`，单测注入假的传输回放录制报文。库自带的协议级 ping 与自动
重连都不用：官方要求的是应用层心跳，重连退避与缺口判断要由会话层掌握。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final, Protocol

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import InvalidProxy, WebSocketException

from chain.config import Settings
from common.logging import get_logger
from netkit import CollectorError, describe_error

__all__ = [
    "WsConfig",
    "WsConnect",
    "WsConnection",
    "WsTransportError",
    "backoff_delay",
    "websockets_connect",
]

_log = get_logger(__name__)
_CLOSE_TIMEOUT_S: Final = 5.0
_MAX_EXPONENT: Final = 30


class WsTransportError(CollectorError):
    """建连失败、连接已断开或收发失败；会话层据此重连，不向外抛。"""


class WsConnection(Protocol):
    """一条已建立的连接（只收发文本）。"""

    async def recv(self) -> str:
        """收一条报文；连接断开抛 `WsTransportError`。取消是安全的，不丢报文。"""
        ...

    async def send(self, text: str) -> None: ...

    async def close(self) -> None:
        """关闭；可重复调用，不抛异常。"""
        ...


WsConnect = Callable[[str], Awaitable[WsConnection]]
"""按 URL 建立连接；失败抛 `WsTransportError`。"""


@dataclass(frozen=True, slots=True)
class WsConfig:
    """连接与重连参数。

    Attributes:
        proxy: 出站代理；None 为直连。
        heartbeat_s: 应用层心跳的间隔；服务端 60 秒没有下发过消息就会断开，要明显小于它。
        idle_timeout_s: 这么久没收到任何报文（含心跳应答）就判定连接已死。
        reconnect_base_s / reconnect_max_s / jitter: 重连的指数退避。
        tick_s: 没有报文时至少这么久唤醒一次消费方。
    """

    proxy: str | None = None
    open_timeout_s: float = 10.0
    heartbeat_s: float = 20.0
    idle_timeout_s: float = 40.0
    reconnect_base_s: float = 0.5
    reconnect_max_s: float = 30.0
    jitter: float = 0.2
    tick_s: float = 1.0
    user_agent: str = "chain-collector/0.1"

    @classmethod
    def from_settings(cls, settings: Settings) -> WsConfig:
        """空闲超时 = 心跳间隔 + 等应答的时限；退避的基数与抖动沿用 HTTP 的配置。"""
        return cls(
            proxy=settings.http_proxy,
            open_timeout_s=settings.ws_open_timeout_s,
            heartbeat_s=settings.ws_ping_interval_s,
            idle_timeout_s=settings.ws_ping_interval_s + settings.ws_ping_timeout_s,
            reconnect_base_s=settings.http_backoff_base_s,
            reconnect_max_s=settings.ws_reconnect_max_s,
            jitter=settings.http_backoff_jitter,
            user_agent=settings.http_user_agent,
        )


def backoff_delay(attempt: int, config: WsConfig, *, rand: float) -> float:
    """第 `attempt` 次（从 0 起）重连前的等待秒数：指数增长、封顶，再乘 `1 ± jitter`。"""
    base = min(config.reconnect_max_s, config.reconnect_base_s * (2 ** min(attempt, _MAX_EXPONENT)))
    return min(config.reconnect_max_s, base * (1.0 + config.jitter * (2.0 * rand - 1.0)))


class _Adapter:
    """`websockets` 连接 → `WsConnection`：统一异常、统一成文本。"""

    def __init__(self, conn: ClientConnection) -> None:
        self._conn = conn

    async def recv(self) -> str:
        try:
            data = await self._conn.recv()
        except (WebSocketException, OSError) as exc:
            raise WsTransportError(f"连接已断开: {_describe(exc)}") from exc
        return data if isinstance(data, str) else bytes(data).decode("utf-8", errors="replace")

    async def send(self, text: str) -> None:
        try:
            await self._conn.send(text)
        except (WebSocketException, OSError) as exc:
            raise WsTransportError(f"发送失败: {_describe(exc)}") from exc

    async def close(self) -> None:
        try:
            await self._conn.close()
        except (WebSocketException, OSError) as exc:
            _log.debug("hl_ws_close_failed", error=_describe(exc))


def websockets_connect(config: WsConfig) -> WsConnect:
    """真实传输。"""

    async def _connect(url: str) -> WsConnection:
        try:
            conn = await connect(
                url,
                proxy=config.proxy,
                open_timeout=config.open_timeout_s,
                ping_interval=None,
                close_timeout=_CLOSE_TIMEOUT_S,
                user_agent_header=config.user_agent,
            )
        except (WebSocketException, OSError, TimeoutError) as exc:
            raise WsTransportError(f"连接失败: {_describe(exc)}") from exc
        return _Adapter(conn)

    return _connect


def _describe(exc: BaseException) -> str:
    """异常的简短说明，会随健康条目对外发布：代理地址无效时它的文本里有完整地址，只给类型名。"""
    return type(exc).__name__ if isinstance(exc, InvalidProxy) else describe_error(exc)
