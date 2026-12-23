"""大额主动成交流（`chain.ports.BigTradeStream`）：会话事件 → 编解码 → 聚合器 → 单元。

连接管理在 `ws_session`，合并与分档规则在 `big_agg`，协议细节在 `big_codecs`。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import asdict, dataclass, replace
from typing import Final

from chain.collectors.cex.big_agg import BigAggConfig, BigTradeAggregator
from chain.collectors.cex.big_codecs import BigCodec, Prints, Rejected, Subscribed
from chain.collectors.cex.ws_session import (
    WsClosed,
    WsEvent,
    WsMessage,
    WsOpened,
    WsSession,
    pump,
)
from chain.collectors.cex.ws_transport import WsConfig, WsConnect
from chain.domain import CEX_BIG_SOURCES, BigTradeCell, CexVenue, SourceHealth
from common.clock import Clock
from common.logging import get_logger
from netkit import ResponseFormatError

__all__ = ["CexBigTradeStream"]

_NOT_CONNECTED: Final = "尚未连接"
_MS_PER_S: Final = 1000
_MAX_INVALID_STREAK: Final = 20
"""连续这么多条报文解不出来，就认为对方改了格式，健康转为不可用。"""
_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class _Status:
    """连接状况的不可变快照。"""

    online: bool = False
    last_rx_ms: int | None = None
    offline_since_ms: int | None = None
    lag_ms: int | None = None
    invalid_streak: int = 0
    error: str | None = _NOT_CONNECTED


class CexBigTradeStream:
    """一个实例同一时间只服务一个 `cells()` 迭代。"""

    def __init__(
        self,
        codec: BigCodec,
        *,
        agg: BigAggConfig,
        connect: WsConnect,
        config: WsConfig,
        clock: Clock,
        on_close: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """`on_close`：`aclose()` 时额外调用（释放编解码器用到的 REST 客户端）。"""
        self._codec = codec
        self._agg_cfg = agg
        self._connect = connect
        self._cfg = config
        self._clock = clock
        self._on_close = on_close
        self._source = CEX_BIG_SOURCES[codec.venue]
        self._session: WsSession | None = None
        self._status = _Status()
        self._closed = False
        self._log = _log.bind(source=self._source)

    @property
    def venue(self) -> CexVenue:
        """场所。"""
        return self._codec.venue

    @property
    def codec(self) -> BigCodec:
        """协议细节（冒烟检查复用）。"""
        return self._codec

    def health(self) -> SourceHealth:
        """在线、最近 `idle_timeout_s` 内收到过报文、且报文解得出来才算可用。"""
        status = self._status
        error = status.error
        stale_ms = int(self._cfg.idle_timeout_s * _MS_PER_S)
        if status.online and status.last_rx_ms is not None:
            silent_ms = self._clock.now_ms() - status.last_rx_ms
            if silent_ms > stale_ms:
                error = f"已超过 {stale_ms // _MS_PER_S} 秒未收到报文"
            elif status.invalid_streak >= _MAX_INVALID_STREAK:
                error = f"连续 {status.invalid_streak} 条报文无法解析，格式可能已变"
        return SourceHealth(
            source=self._source,
            ok=error is None,
            last_ok_ms=status.last_rx_ms,
            latency_ms=status.lag_ms,
            error=error,
        )

    async def aclose(self) -> None:
        """结束进行中的迭代并断开连接；可重复调用。"""
        already_closed, self._closed = self._closed, True
        if self._session is not None:
            await self._session.aclose()
        if self._on_close is not None and not already_closed:
            await self._on_close()

    async def cells(self, symbol: str) -> AsyncGenerator[BigTradeCell]:
        """见 `chain.ports.BigTradeStream.cells`；迟到修订会整分钟重发，规则见 `big_agg`。"""
        if self._session is not None:
            raise RuntimeError(f"{self._source} 已有进行中的迭代")
        if self._closed:
            return
        codec = self._codec
        agg = BigTradeAggregator(codec.venue, symbol, self._agg_cfg)
        session = WsSession(
            url=codec.url(symbol),
            connect=self._connect,
            config=self._cfg,
            clock=self._clock,
            source=self._source,
            subscribe=codec.subscribe_messages(symbol),
            heartbeat=codec.heartbeat,
            prepare=lambda: codec.prepare(symbol),
        )
        self._session = session
        self._log.info("big_stream_started", symbol=symbol, url=codec.url(symbol))
        try:
            async for event in pump(session, self._clock, tick_s=self._cfg.tick_s):
                await self._handle(event, agg, session, symbol)
                ready = agg.drain(self._clock.now_ms())
                if ready:
                    self._log_cells(ready, agg)
                for cell in ready:
                    yield cell
        finally:
            await session.aclose()
            self._session = None
            self._status = replace(self._status, online=False, error=_NOT_CONNECTED)
            self._log.info("big_stream_stopped", symbol=symbol, totals=asdict(agg.stats))

    # ------------------------------------------------------------ 事件处理
    async def _handle(
        self, event: WsEvent, agg: BigTradeAggregator, session: WsSession, symbol: str
    ) -> None:
        if isinstance(event, WsClosed):
            self._go_offline(event)
        elif isinstance(event, WsOpened):
            self._status = replace(self._status, online=False, error="已连接，等待订阅确认")
        elif isinstance(event, WsMessage):
            await self._on_message(event, agg, session, symbol)

    async def _on_message(
        self, event: WsMessage, agg: BigTradeAggregator, session: WsSession, symbol: str
    ) -> None:
        self._status = replace(self._status, last_rx_ms=event.recv_ms)
        try:
            decoded = self._codec.decode(event.text, symbol)
        except ResponseFormatError as exc:
            streak = self._status.invalid_streak + 1
            self._status = replace(self._status, invalid_streak=streak)
            if streak <= _MAX_INVALID_STREAK:  # 格式整体变了会每条都坏，只记前面若干条
                self._log.warning("big_message_invalid", error=str(exc), streak=streak)
            return
        if isinstance(decoded, Rejected):
            self._log.error("big_stream_rejected", reason=decoded.reason)
            await session.fail(decoded.reason)
        elif isinstance(decoded, Subscribed):
            self._go_online(session, event.recv_ms)
        elif isinstance(decoded, Prints) and decoded.items:
            self._go_online(session, event.recv_ms)  # 币安没有订阅应答：数据到了就算成功
            for trade in decoded.items:
                agg.add(trade)
            lag_ms = max(0, event.recv_ms - decoded.items[-1].ts_ms)
            self._status = replace(self._status, lag_ms=lag_ms, invalid_streak=0)

    def _go_online(self, session: WsSession, now_ms: int) -> None:
        if self._status.online:
            return
        session.confirm()
        since_ms = self._status.offline_since_ms
        self._status = replace(self._status, online=True, error=None, offline_since_ms=None)
        self._log.info(
            "big_stream_online",
            gap_ms=None if since_ms is None else now_ms - since_ms,
            gap_from_ms=since_ms,
        )

    def _go_offline(self, event: WsClosed) -> None:
        """断线期间的大额成交补不回来：把缺口写进日志。"""
        since_ms = self._status.offline_since_ms
        if since_ms is None:
            since_ms = event.at_ms if event.last_rx_ms is None else event.last_rx_ms
        self._status = replace(
            self._status,
            online=False,
            offline_since_ms=since_ms,
            error=f"重连中: {event.reason}",
        )
        self._log.warning("big_stream_offline", reason=event.reason, since_ms=since_ms)

    def _log_cells(self, cells: tuple[BigTradeCell, ...], agg: BigTradeAggregator) -> None:
        self._log.info(
            "big_cells",
            first_open_ms=cells[0].open_ms,
            last_open_ms=cells[-1].open_ms,
            cells=len(cells),
            orders=sum(cell.n for cell in cells),
            totals=asdict(agg.stats),
        )
