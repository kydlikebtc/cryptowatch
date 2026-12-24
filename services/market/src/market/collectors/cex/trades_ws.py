"""通用成交流（`market.ports.TradeStream`）：会话事件 → 场所编解码 → 聚合器 → `TradeBucket`。

各场所只需提供一个 `TradeCodec`（URL、订阅报文、心跳文本、报文解码），见
`bybit_ws` / `okx_ws` / `coinbase_ws`。连接管理在 `session_ws`，聚合规则在 `trade_agg`。
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol

from common.clock import Clock
from common.logging import get_logger
from market.collectors.cex.session_ws import (
    WsClosed,
    WsEvent,
    WsMessage,
    WsOpened,
    WsSession,
    WsTick,
    event_ms,
    pump,
)
from market.collectors.cex.trade_agg import AggConfig, Trade, TradeAggregator
from market.collectors.cex.transport_ws import WsConfig, WsConnect
from market.domain import MarketKind, SourceHealth, TradeBucket, Venue
from netkit import ResponseFormatError

__all__ = [
    "Decoded",
    "Ignored",
    "Rejected",
    "SeqAnchor",
    "Subscribed",
    "TradeBatch",
    "TradeCodec",
    "WsTradeStream",
    "parse_json_object",
    "to_float",
    "to_int",
]

_log = get_logger(__name__)
_NOT_CONNECTED = "尚未连接"
_MS_PER_S = 1000


# ---------------------------------------------------------------- 解码结果
@dataclass(frozen=True, slots=True)
class Subscribed:
    """订阅确认：从这一刻起成交不会漏。"""


@dataclass(frozen=True, slots=True)
class TradeBatch:
    """一条报文里的成交（可能为空：别的标的、被过滤的大宗成交）。"""

    trades: tuple[Trade, ...]


@dataclass(frozen=True, slots=True)
class SeqAnchor:
    """序号锚点：订阅前的最后一笔成交，只用来校准序号，不计量。"""

    seq: int
    ts_ms: int


@dataclass(frozen=True, slots=True)
class Ignored:
    """与成交无关的报文（心跳应答、提示）。"""


@dataclass(frozen=True, slots=True)
class Rejected:
    """服务端拒绝订阅或通知即将断开：需要断开重连。"""

    reason: str


Decoded = Subscribed | TradeBatch | SeqAnchor | Ignored | Rejected


class TradeCodec(Protocol):
    """一个场所的成交流协议细节。"""

    @property
    def venue(self) -> Venue: ...

    @property
    def market(self) -> MarketKind: ...

    @property
    def url(self) -> str: ...

    @property
    def heartbeat(self) -> str | None:
        """应用层心跳文本；None 表示不需要。"""
        ...

    def subscribe_messages(self, symbol: str) -> tuple[str, ...]: ...

    async def prepare(self, symbol: str) -> None:
        """每次建连前的准备（如拉取合约面值）；失败抛 `CollectorError`。"""
        ...

    def decode(self, text: str, symbol: str) -> Decoded:
        """解码一条报文；结构与官方文档不符抛 `ResponseFormatError`。"""
        ...


# ---------------------------------------------------------------- 解析工具
def parse_json_object(text: str) -> Mapping[str, Any]:
    """报文必须是 JSON 对象。"""
    try:
        body = json.loads(text)
    except ValueError as exc:
        raise ResponseFormatError(f"不是合法 JSON: {text[:80]!r}") from exc
    if not isinstance(body, dict):
        raise ResponseFormatError(f"报文不是 JSON 对象: {text[:80]!r}")
    return body


def to_float(row: Mapping[str, Any], key: str, *, positive: bool = True) -> float:
    """取数值字段（交易所多以字符串给出）；缺失、非数、非有限或（要求时）非正都算格式错误。"""
    raw = row.get(key)
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ResponseFormatError(f"字段 {key} 不是数值: {raw!r}") from exc
    if value != value or value in (float("inf"), float("-inf")) or (positive and value <= 0):
        raise ResponseFormatError(f"字段 {key} 取值非法: {raw!r}")
    return value


def to_int(row: Mapping[str, Any], key: str) -> int:
    """取整数字段（数字或数字字符串）。"""
    raw = row.get(key)
    if isinstance(raw, bool) or not isinstance(raw, int | str):
        raise ResponseFormatError(f"字段 {key} 不是整数: {raw!r}")
    try:
        return int(raw)
    except ValueError as exc:
        raise ResponseFormatError(f"字段 {key} 不是整数: {raw!r}") from exc


# ---------------------------------------------------------------- 成交流
@dataclass(frozen=True, slots=True)
class _Status:
    """连接健康的不可变快照；每次变化整体替换。"""

    online: bool = False
    last_rx_ms: int | None = None
    lag_ms: int | None = None
    error: str | None = _NOT_CONNECTED


class WsTradeStream:
    """`TradeStream` 的实现：一个实例同一时间只服务一个 `buckets()` 迭代。"""

    def __init__(
        self,
        codec: TradeCodec,
        *,
        connect: WsConnect,
        config: WsConfig,
        clock: Clock,
        agg: AggConfig | None = None,
        on_close: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """
        Args:
            agg: 聚合参数；缺省用 `AggConfig()` 的自定基线。
            on_close: `aclose()` 时额外调用（释放编解码器用到的 REST 客户端等）。
        """
        self._codec = codec
        self._on_close = on_close
        self._connect = connect
        self._cfg = config
        self._clock = clock
        self._agg_cfg = agg or AggConfig()
        self._stale_ms = int(config.idle_timeout_s * _MS_PER_S)
        self._source = f"{codec.venue}.ws"
        self._session: WsSession | None = None
        self._status = _Status()
        self._closed = False
        self._unsent: tuple[TradeBucket, ...] = ()
        self._log = _log.bind(source=self._source)

    @property
    def venue(self) -> Venue:
        return self._codec.venue

    @property
    def market(self) -> MarketKind:
        return self._codec.market

    def health(self) -> SourceHealth:
        """在线且最近 `idle_timeout_s` 内收到过报文才算可用。"""
        status = self._status
        error = status.error
        stale_ms = self._stale_ms
        if status.online and status.last_rx_ms is not None:
            silent_ms = self._clock.now_ms() - status.last_rx_ms
            error = f"已超过 {stale_ms // _MS_PER_S} 秒未收到报文" if silent_ms > stale_ms else None
        return SourceHealth(
            source=self._source,
            ok=error is None,
            last_ok_ms=status.last_rx_ms,
            latency_ms=status.lag_ms,
            error=error,
        )

    async def aclose(self) -> None:
        """结束正在进行的迭代并断开连接；可重复调用。"""
        already_closed, self._closed = self._closed, True
        if self._session is not None:
            await self._session.aclose()
        if self._on_close is not None and not already_closed:
            await self._on_close()

    def take_unsent(self) -> tuple[TradeBucket, ...]:
        """见 `market.ports_p6.UnsentBuckets`。"""
        unsent, self._unsent = self._unsent, ()
        return unsent

    async def buckets(self, symbol: str) -> AsyncGenerator[TradeBucket]:
        """见 `market.ports.TradeStream.buckets`。

        修订桶（同一分钟攒一小会儿再重发一次）的规则见 `trade_agg`。
        """
        if self._session is not None:
            raise RuntimeError(f"{self._source} 已有进行中的成交流迭代")
        if self._closed:
            return
        codec = self._codec
        agg = TradeAggregator(
            venue=codec.venue,
            market=codec.market,
            symbol=symbol,
            start_ms=self._clock.now_ms(),
            config=self._agg_cfg,
        )
        session = WsSession(
            url=codec.url,
            connect=self._connect,
            config=self._cfg,
            clock=self._clock,
            source=self._source,
            subscribe=codec.subscribe_messages(symbol),
            heartbeat=codec.heartbeat,
            prepare=lambda: codec.prepare(symbol),
        )
        self._session = session
        self._log.info("trade_stream_started", symbol=symbol, url=codec.url)
        newest_ms = -1
        try:
            async for event in pump(session, self._clock, tick_s=self._cfg.tick_s):
                self._check_silence(event, agg)
                await self._handle(event, agg, session, symbol)
                now_ms = self._clock.now_ms()
                self._check_silence(WsTick(now_ms), agg)  # 睡着之前收到的报文，醒来才轮到处理
                for bucket in agg.drain(now_ms):
                    if bucket.open_ms > newest_ms:  # 修订桶由聚合器记日志，一次合并只记一条
                        newest_ms = bucket.open_ms
                        self._log_bucket(bucket)
                    yield bucket
        finally:
            self._close_books(agg)
            await session.aclose()
            self._session = None
            self._status = replace(self._status, online=False, error=_NOT_CONNECTED)
            self._log.info("trade_stream_stopped", symbol=symbol, **_stats(agg))

    # ------------------------------------------------------------ 事件处理
    def _close_books(self, agg: TradeAggregator) -> None:
        """停流：交出攒着的修订。

        网络停顿还没到空闲超时就停机的话，最后一条报文之后走完的分钟只收到了一部分，而重启后
        没有谁会再回来改它，所以在这里改成不完整。
        """
        if self._status.online and self._status.last_rx_ms is not None:
            agg.set_offline(self._status.last_rx_ms)
        self._unsent = agg.flush()

    def _check_silence(self, event: WsEvent, agg: TradeAggregator) -> None:
        """在线却静默超过空闲超时：按断线处理，直到这条连接再有动静。

        机器睡眠时会话层的单调钟不走，空闲超时不会按时触发；醒来后若不先标断线，睡过去的分钟
        会被当成「完整的 0」一口气产出，而修订只能回改最近几分钟。
        """
        last_ms, now_ms = self._status.last_rx_ms, event_ms(event)
        if not self._status.online or last_ms is None:
            return
        if now_ms - last_ms > self._stale_ms and not agg.offline:
            self._log.warning("trade_stream_silent", last_rx_ms=last_ms, silent_ms=now_ms - last_ms)
            agg.set_offline(last_ms)
        if agg.offline and isinstance(event, WsMessage):
            agg.set_online(now_ms)

    async def _handle(
        self, event: WsEvent, agg: TradeAggregator, session: WsSession, symbol: str
    ) -> None:
        if isinstance(event, WsClosed):
            agg.set_offline(event.at_ms if event.last_rx_ms is None else event.last_rx_ms)
            self._status = replace(self._status, online=False, error=f"重连中: {event.reason}")
            self._log.warning("trade_stream_offline", reason=event.reason, **_stats(agg))
        elif isinstance(event, WsOpened):
            self._status = replace(self._status, online=False, error="已连接，等待订阅确认")
        elif isinstance(event, WsMessage):
            await self._on_message(event, agg, session, symbol)

    async def _on_message(
        self, event: WsMessage, agg: TradeAggregator, session: WsSession, symbol: str
    ) -> None:
        self._status = replace(self._status, last_rx_ms=event.recv_ms)
        try:
            decoded = self._codec.decode(event.text, symbol)
        except ResponseFormatError as exc:
            # 解不出来的报文可能就是成交：这一分钟不能再算完整
            agg.mark_gap(event.recv_ms, event.recv_ms)
            self._log.warning("trade_message_invalid", error=str(exc))
            return
        if isinstance(decoded, Rejected):
            self._log.error("trade_stream_rejected", reason=decoded.reason)
            await session.fail(decoded.reason)
        elif isinstance(decoded, Subscribed):
            self._go_online(agg, session, event.recv_ms)
        elif isinstance(decoded, SeqAnchor):
            agg.anchor(decoded.seq, decoded.ts_ms)
        elif isinstance(decoded, TradeBatch):
            self._on_trades(decoded.trades, agg, session, event.recv_ms)

    def _go_online(self, agg: TradeAggregator, session: WsSession, now_ms: int) -> None:
        if self._status.online:
            return
        session.confirm()
        agg.set_online(now_ms)
        self._status = replace(self._status, online=True, error=None)
        self._log.info("trade_stream_online")

    def _on_trades(
        self, trades: tuple[Trade, ...], agg: TradeAggregator, session: WsSession, recv_ms: int
    ) -> None:
        if not trades:
            return
        self._go_online(agg, session, recv_ms)  # 有的场所先推数据后推确认：数据到了就算订阅成功
        for trade in trades:
            agg.add(trade)
        self._status = replace(self._status, lag_ms=max(0, recv_ms - trades[-1].ts_ms))

    def _log_bucket(self, bucket: TradeBucket) -> None:
        self._log.info(
            "trade_bucket",
            open_ms=bucket.open_ms,
            buy_base=round(bucket.buy_base, 8),
            sell_base=round(bucket.sell_base, 8),
            trades=bucket.trades,
            complete=bucket.complete,
        )


def _stats(agg: TradeAggregator) -> dict[str, int]:
    stats = agg.stats
    return {
        "trades": stats.trades,
        "duplicates": stats.duplicates,
        "late_dropped": stats.late_dropped,
        "seq_gaps": stats.seq_gaps,
        "revised": stats.revised,
    }
