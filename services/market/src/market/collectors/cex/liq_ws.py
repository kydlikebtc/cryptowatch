"""通用强平流（`market.ports.LiqStream`）：会话事件 → 场所编解码 → 聚合 → `LiqBucket`。

各场所只需提供一个 `LiqCodec`（地址、订阅报文、心跳文本、报文解码、是否只是下限估计），见
`binance_liq_ws` / `bybit_liq_ws`。连接管理沿用成交流的 `session_ws`（重连、空闲超时、心跳），
聚合规则在 `liq_agg`。

与成交流的区别：强平可以很久不出现，所以每个场所都必须有应用层心跳——靠心跳应答判活，
否则空闲超时会让连接不停地重连、把每一分钟都标成不完整。

注意：这个类**没有** `market` 属性——运行时按协议归类采集器，有了它会被当成成交流。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import dataclass, replace
from typing import Protocol

from common.clock import Clock
from common.logging import get_logger
from market.collectors.cex import liq_agg
from market.collectors.cex.liq_agg import LiqAggConfig, LiqAggState, LiqEvent, LiqMeta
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
from market.collectors.cex.trades_ws import Ignored, Rejected, Subscribed
from market.collectors.cex.transport_ws import WsConfig, WsConnect
from market.domain import SourceHealth, Venue
from market.domain_p2 import LiqBucket
from netkit import ResponseFormatError

__all__ = ["LiqBatch", "LiqCodec", "LiqDecoded", "WsLiqStream"]

_log = get_logger(__name__)
_NOT_CONNECTED = "尚未连接"
_MS_PER_S = 1000


@dataclass(frozen=True, slots=True)
class LiqBatch:
    """一条报文里的强平（可能为空）。"""

    events: tuple[LiqEvent, ...]


LiqDecoded = Subscribed | LiqBatch | Ignored | Rejected


class LiqCodec(Protocol):
    """一个场所的强平流协议细节。"""

    @property
    def venue(self) -> Venue: ...

    @property
    def lower_bound(self) -> bool:
        """该所的流是否是抽样 / 限频快照（数值只是下限估计）；对照官方文档如实填写。"""
        ...

    @property
    def heartbeat(self) -> str:
        """应用层心跳文本（必须有，且服务端会应答）。"""
        ...

    def url(self, symbol: str) -> str: ...

    def subscribe_messages(self, symbol: str) -> tuple[str, ...]: ...

    def decode(self, text: str, symbol: str) -> LiqDecoded:
        """解码一条报文；结构与官方文档不符抛 `ResponseFormatError`。"""
        ...


@dataclass(frozen=True, slots=True)
class _Status:
    """连接健康的不可变快照；每次变化整体替换。"""

    online: bool = False
    last_rx_ms: int | None = None
    lag_ms: int | None = None
    error: str | None = _NOT_CONNECTED


class WsLiqStream:
    """`LiqStream` 的实现：一个实例同一时间只服务一个 `buckets()` 迭代。"""

    def __init__(
        self,
        codec: LiqCodec,
        *,
        connect: WsConnect,
        config: WsConfig,
        clock: Clock,
        agg: LiqAggConfig | None = None,
    ) -> None:
        """
        Args:
            agg: 聚合参数；缺省用 `LiqAggConfig()` 的自定基线。
        """
        self._codec = codec
        self._connect = connect
        self._cfg = config
        self._clock = clock
        self._agg_cfg = agg or LiqAggConfig()
        self._stale_ms = int(config.idle_timeout_s * _MS_PER_S)
        self._source = f"{codec.venue}.liq.ws"
        self._session: WsSession | None = None
        self._status = _Status()
        self._state: LiqAggState | None = None
        self._closed = False
        self._unsent: tuple[LiqBucket, ...] = ()
        self._log = _log.bind(source=self._source)

    @property
    def venue(self) -> Venue:
        return self._codec.venue

    def health(self) -> SourceHealth:
        """在线且最近 `idle_timeout_s` 内收到过报文（含心跳应答）才算可用。"""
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
        self._closed = True
        if self._session is not None:
            await self._session.aclose()

    def take_unsent(self) -> tuple[LiqBucket, ...]:
        """见 `market.ports_p6.UnsentBuckets`。"""
        unsent, self._unsent = self._unsent, ()
        return unsent

    async def buckets(self, symbol: str) -> AsyncGenerator[LiqBucket]:
        """见 `market.ports.LiqStream.buckets`；修订桶的规则见 `liq_agg`。"""
        if self._session is not None:
            raise RuntimeError(f"{self._source} 已有进行中的强平流迭代")
        if self._closed:
            return
        codec = self._codec
        meta = LiqMeta(venue=codec.venue, symbol=symbol, lower_bound=codec.lower_bound)
        url = codec.url(symbol)
        session = WsSession(
            url=url,
            connect=self._connect,
            config=self._cfg,
            clock=self._clock,
            source=self._source,
            subscribe=codec.subscribe_messages(symbol),
            heartbeat=codec.heartbeat,
        )
        self._session = session
        self._state = liq_agg.init_state(self._clock.now_ms())
        self._log.info("liq_stream_started", symbol=symbol, url=url, lower_bound=meta.lower_bound)
        newest_ms = -1
        try:
            async for event in pump(session, self._clock, tick_s=self._cfg.tick_s):
                state = self._check_silence(event, self._state)
                state = await self._handle(event, state, session, symbol)
                now_ms = self._clock.now_ms()
                state = self._check_silence(WsTick(now_ms), state)  # 睡着之前收到、醒来才处理的
                self._state, ready = liq_agg.drain(state, now_ms, self._agg_cfg, meta)
                for bucket in ready:
                    if bucket.open_ms > newest_ms:  # 修订桶由聚合函数记日志，一次合并只记一条
                        newest_ms = bucket.open_ms
                        self._log_bucket(bucket)
                    yield bucket
        finally:
            self._state, self._unsent = liq_agg.flush(self._state, meta)
            await session.aclose()
            self._session = None
            self._status = replace(self._status, online=False, error=_NOT_CONNECTED)
            self._log.info("liq_stream_stopped", symbol=symbol, **_stats(self._state))

    # ------------------------------------------------------------ 事件处理
    def _check_silence(self, event: WsEvent, state: LiqAggState) -> LiqAggState:
        """在线却静默超过空闲超时：按断线处理，理由见 `WsTradeStream._check_silence`。"""
        last_ms, now_ms = self._status.last_rx_ms, event_ms(event)
        if not self._status.online or last_ms is None:
            return state
        if now_ms - last_ms > self._stale_ms and state.offline_from is None:
            self._log.warning("liq_stream_silent", last_rx_ms=last_ms, silent_ms=now_ms - last_ms)
            state = liq_agg.set_offline(state, last_ms, self._agg_cfg)
        if state.offline_from is not None and isinstance(event, WsMessage):
            state = liq_agg.set_online(state, now_ms, self._agg_cfg)
        return state

    async def _handle(
        self, event: WsEvent, state: LiqAggState, session: WsSession, symbol: str
    ) -> LiqAggState:
        if isinstance(event, WsClosed):
            since_ms = event.at_ms if event.last_rx_ms is None else event.last_rx_ms
            self._status = replace(self._status, online=False, error=f"重连中: {event.reason}")
            self._log.warning("liq_stream_offline", reason=event.reason, **_stats(state))
            return liq_agg.set_offline(state, since_ms, self._agg_cfg)
        if isinstance(event, WsOpened):
            self._status = replace(self._status, online=False, error="已连接，等待订阅确认")
            return state
        if isinstance(event, WsMessage):
            return await self._on_message(event, state, session, symbol)
        return state

    async def _on_message(
        self, event: WsMessage, state: LiqAggState, session: WsSession, symbol: str
    ) -> LiqAggState:
        self._status = replace(self._status, last_rx_ms=event.recv_ms)
        try:
            decoded = self._codec.decode(event.text, symbol)
        except ResponseFormatError as exc:
            # 解不出来的报文可能就是一笔强平：这一分钟不能再算完整
            self._log.warning("liq_message_invalid", error=str(exc))
            return liq_agg.mark_gap(state, event.recv_ms, event.recv_ms, self._agg_cfg)
        if isinstance(decoded, Rejected):
            self._log.error("liq_stream_rejected", reason=decoded.reason)
            await session.fail(decoded.reason)
            return state
        if isinstance(decoded, Subscribed):
            return self._go_online(state, session, event.recv_ms)
        if isinstance(decoded, LiqBatch) and decoded.events:
            return self._on_events(decoded.events, state, session, event.recv_ms)
        return state

    def _go_online(self, state: LiqAggState, session: WsSession, now_ms: int) -> LiqAggState:
        if self._status.online:
            return state
        session.confirm()
        self._status = replace(self._status, online=True, error=None)
        self._log.info("liq_stream_online")
        return liq_agg.set_online(state, now_ms, self._agg_cfg)

    def _on_events(
        self, events: tuple[LiqEvent, ...], state: LiqAggState, session: WsSession, recv_ms: int
    ) -> LiqAggState:
        state = self._go_online(state, session, recv_ms)  # 数据到了就算订阅成功
        for item in events:
            state = liq_agg.add(state, item, self._agg_cfg)
        self._status = replace(self._status, lag_ms=max(0, recv_ms - events[-1].ts_ms))
        return state

    def _log_bucket(self, bucket: LiqBucket) -> None:
        emit = self._log.info if bucket.events or not bucket.complete else self._log.debug
        emit(
            "liq_bucket",
            open_ms=bucket.open_ms,
            long_usd=round(bucket.long_usd, 2),
            short_usd=round(bucket.short_usd, 2),
            events=bucket.events,
            complete=bucket.complete,
            lower_bound=bucket.lower_bound,
        )


def _stats(state: LiqAggState | None) -> dict[str, int]:
    if state is None:
        return {}
    stats = state.stats
    return {
        "events": stats.events,
        "duplicates": stats.duplicates,
        "late_dropped": stats.late_dropped,
        "revised": stats.revised,
    }
