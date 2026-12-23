"""WS 传输层：连接协议、连接参数与基于 `websockets` 的真实实现。

上层（`session_ws`）只依赖 `WsConnection` / `WsConnect` 两个协议，单测注入假的传输回放录制报文。
真实实现用 `websockets.asyncio.client.connect`（17.x）：

- 库自带的协议级 ping 关闭（`ping_interval=None`）：各所要求的是应用层心跳（Bybit `{"op":"ping"}`、
  OKX 文本 `ping`），Coinbase 官方示例也关闭了它；服务端发来的 ping 帧库会自动回 pong（币安要求）。
  存活判定统一由会话层的「空闲超时」负责。
- 不用库的自动重连迭代：重连退避、缺口标记要由会话层掌握。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final, Protocol

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import InvalidProxy, WebSocketException

from common.clock import Clock
from common.logging import get_logger
from market.config import Settings
from netkit import (
    CollectorError,
    HealthTracker,
    HttpClient,
    RetryPolicy,
    TokenBucket,
    build_async_client,
    describe_error,
)

__all__ = [
    "AUX_GROUP",
    "WsConfig",
    "WsConnect",
    "WsConnection",
    "WsTransportError",
    "aux_http_client",
    "backoff_delay",
    "websockets_connect",
]

_log = get_logger(__name__)
_CLOSE_TIMEOUT_S: Final = 5.0
AUX_GROUP: Final = "public"
"""`aux_http_client` 的限流分组名。"""


class WsTransportError(CollectorError):
    """连接建立失败、连接已断开或收发失败；会话层据此重连，不向外抛。"""


class WsConnection(Protocol):
    """一条已建立的 WS 连接（只收发文本）。"""

    async def recv(self) -> str:
        """收一条报文；连接断开抛 `WsTransportError`。取消是安全的，不丢报文。"""
        ...

    async def send(self, text: str) -> None: ...

    async def close(self) -> None:
        """关闭连接；可重复调用，不抛异常。"""
        ...


WsConnect = Callable[[str], Awaitable[WsConnection]]
"""按 URL 建立连接；失败抛 `WsTransportError`。"""


@dataclass(frozen=True, slots=True)
class WsConfig:
    """连接与重连参数。

    Attributes:
        proxy: 出站代理（`http://` / `socks5://`）；None 为直连。
        open_timeout_s: 握手超时。
        heartbeat_interval_s: 应用层心跳的发送间隔；场所不需要心跳时被忽略。
        idle_timeout_s: 这么久没收到任何报文（含心跳应答）就判定连接已死并重连。
        reconnect_base_s / reconnect_max_s / reconnect_jitter: 重连的指数退避
            （基数、上限、抖动比例）。
        tick_s: 没有报文时也至少这么久唤醒一次消费方（让走完的分钟按时产出、让兜底轮询按时触发）。
        user_agent: 握手的 `User-Agent`。
    """

    proxy: str | None = None
    open_timeout_s: float = 10.0
    heartbeat_interval_s: float = 20.0
    idle_timeout_s: float = 40.0
    reconnect_base_s: float = 0.5
    reconnect_max_s: float = 30.0
    reconnect_jitter: float = 0.2
    tick_s: float = 1.0
    user_agent: str = "market-collector/0.1"

    def __post_init__(self) -> None:
        positive = (
            self.open_timeout_s,
            self.heartbeat_interval_s,
            self.idle_timeout_s,
            self.tick_s,
        )
        if min(positive) <= 0 or self.reconnect_base_s < 0 or self.reconnect_max_s < 0:
            raise ValueError(f"WS 时间参数必须为正: {self}")
        if not 0 <= self.reconnect_jitter <= 1:
            raise ValueError(f"reconnect_jitter 必须在 [0, 1]: {self.reconnect_jitter}")

    @classmethod
    def from_settings(cls, settings: Settings, *, app_heartbeat: bool) -> WsConfig:
        """由运行配置导出。

        `MARKET_WS_PING_INTERVAL_S` 用作应用层心跳间隔，`MARKET_WS_PING_TIMEOUT_S` 是心跳发出后
        等应答的时限：有应用层心跳的场所空闲超时 = 两者之和；没有的（Coinbase 每秒一条 heartbeat、
        币安成交密集）空闲超时 = 后者。重连退避的基数与抖动沿用 HTTP 的配置。
        """
        idle_s = settings.ws_ping_timeout_s
        if app_heartbeat:
            idle_s += settings.ws_ping_interval_s
        return cls(
            proxy=settings.http_proxy,
            open_timeout_s=settings.ws_open_timeout_s,
            heartbeat_interval_s=settings.ws_ping_interval_s,
            idle_timeout_s=idle_s,
            reconnect_base_s=settings.http_backoff_base_s,
            reconnect_max_s=settings.ws_reconnect_max_s,
            reconnect_jitter=settings.http_backoff_jitter,
            user_agent=settings.http_user_agent,
        )


def backoff_delay(attempt: int, config: WsConfig, *, rand: float) -> float:
    """第 `attempt` 次（从 0 起）重连前的等待秒数：指数退避封顶，再乘 `1 ± jitter`。

    Args:
        rand: [0, 1) 的随机数，由调用方提供以便测试。
    """
    base = min(config.reconnect_max_s, config.reconnect_base_s * (2 ** min(attempt, 30)))
    spread = 1.0 + config.reconnect_jitter * (2.0 * rand - 1.0)
    return min(config.reconnect_max_s, base * spread)


class _WebsocketsConnection:
    """`websockets` 连接到 `WsConnection` 的适配：统一异常、统一成文本。"""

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
            _log.debug("ws_close_failed", error=_describe(exc))


def websockets_connect(config: WsConfig) -> WsConnect:
    """真实传输：返回按 URL 建立 `websockets` 连接的函数。"""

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
        return _WebsocketsConnection(conn)

    return _connect


def _describe(exc: BaseException) -> str:
    """异常的简短说明，会随健康条目对外发布：代理地址无效时它的文本里有完整地址，只给类型名。"""
    return type(exc).__name__ if isinstance(exc, InvalidProxy) else describe_error(exc)


def aux_http_client(settings: Settings, clock: Clock, *, venue: str, source: str) -> HttpClient:
    """WS 采集器的辅助 REST 客户端（OKX 合约面值、币安最新价兜底）。

    单个限流分组（`AUX_GROUP`），沿用该场所的限流配置。
    """
    limit = settings.limit_for(venue)
    client = build_async_client(
        proxy=settings.http_proxy,
        timeout_s=settings.http_timeout_s,
        max_connections=limit.max_concurrency,
        user_agent=settings.http_user_agent,
    )
    return HttpClient(
        client,
        source=source,
        policy=RetryPolicy.from_settings(settings),
        limiters={AUX_GROUP: TokenBucket(rate_per_s=limit.rps, capacity=limit.burst)},
        max_concurrency=limit.max_concurrency,
        clock=clock,
        health=HealthTracker(
            source,
            fail_threshold=settings.http_health_fail_threshold,
            stale_after_ms=settings.health_stale_ms(),
        ),
    )
