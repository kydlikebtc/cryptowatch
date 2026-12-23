"""实时价推送（规格第 4 节）：订阅价格流，按最小间隔向中继推 `PriceTick`；

价格流超过 `stale_s` 没有新价就退回 REST 轮询，并在健康里标记；价格流恢复后自动切回。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from common.clock import Clock
from common.logging import get_logger
from contract import PriceTick
from market.domain import LastPrice, SourceHealth
from market.ports import PriceSource, PriceStream
from market.runtime.tuning import PRIMARY_VENUE
from publish import Publisher

__all__ = ["PriceConfig", "PricePump"]

_log = get_logger(__name__)
_MS_PER_S = 1000
_FALLBACK_NOTE = "行情流中断，已退回 REST 轮询"
_NO_STREAM_NOTE = "未装配行情流，实时价来自 REST 轮询"
_NO_SOURCE_NOTE = "行情流中断，且没有可用的 REST 兜底"
Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class PriceConfig:
    """实时价参数（来自 `Settings` 的 `price_*` 与 `Tuning`）。"""

    symbol: str
    push_interval_s: float
    stale_s: float
    poll_interval_s: float
    restart_s: float


class PricePump:
    """实时价泵：`on_tick` 收价，`step` 决定是否轮询兜底并推送，`run` 把它们串成常驻任务。"""

    def __init__(
        self,
        stream: PriceStream | None,
        fallback: PriceSource | None,
        publisher: Publisher,
        clock: Clock,
        cfg: PriceConfig,
        *,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._stream = stream
        self._fallback = fallback
        self._publisher = publisher
        self._clock = clock
        self._cfg = cfg
        self._sleep = sleep
        self._started_ms = clock.now_ms()
        self._latest: LastPrice | None = None
        self._last_stream_ms: int | None = None
        self._last_poll_ms: int | None = None
        self._pushed: LastPrice | None = None
        self._pushed_at_ms: int | None = None
        self._polling = False
        self.pushes = 0

    # ------------------------------------------------------------ 状态读取
    def latest(self) -> LastPrice | None:
        """最近一笔价格（价格流或兜底轮询）；还没有为 None。"""
        return self._latest

    @property
    def polling(self) -> bool:
        """当前是否处于 REST 兜底。"""
        return self._polling

    def health(self) -> tuple[SourceHealth, ...]:
        """兜底期间给价格流补一条「不可用」的健康条目；正常时为空（用价格流自报的）。"""
        if not self._polling:
            return ()
        source = f"{PRIMARY_VENUE}.ws"
        if self._stream is not None:
            try:
                source = self._stream.health().source
            except Exception:
                _log.exception("price_stream_health_failed")
        if self._stream is None:
            note = _NO_STREAM_NOTE
        else:
            note = _FALLBACK_NOTE if self._fallback is not None else _NO_SOURCE_NOTE
        return (SourceHealth(source, ok=False, last_ok_ms=self._last_stream_ms, error=note),)

    # ------------------------------------------------------------ 收价与推送
    def on_tick(self, tick: LastPrice) -> None:
        """价格流来了一笔价。"""
        self._latest = tick
        self._last_stream_ms = self._clock.now_ms()

    def _stream_stale(self, now_ms: int) -> bool:
        since_ms = self._last_stream_ms if self._last_stream_ms is not None else self._started_ms
        return self._stream is None or now_ms - since_ms > self._cfg.stale_s * _MS_PER_S

    def _set_polling(self, polling: bool) -> None:
        if polling != self._polling:
            _log.warning("price_fallback_on" if polling else "price_fallback_off")
            self._polling = polling

    async def _poll(self, now_ms: int) -> None:
        due = (
            self._last_poll_ms is None
            or now_ms - self._last_poll_ms >= self._cfg.poll_interval_s * _MS_PER_S
        )
        if self._fallback is None or not due:
            return
        self._last_poll_ms = now_ms
        try:
            snap = await self._fallback.fetch_prices(self._cfg.symbol)
        except Exception as exc:  # 兜底失败只记日志，下一次再试
            _log.warning("price_poll_failed", error=type(exc).__name__, detail=str(exc)[:200])
            return
        price = snap.last_price if snap.last_price is not None else snap.mark_price
        if price is not None:
            # 时刻用快照自带的（交易所的钟），与行情流一致：下游按 ts 单调过滤，混用本机时钟会在
            # 本机偏快时把行情流恢复后的头几秒成交全部当成旧价丢掉。
            self._latest = LastPrice(snap.venue, self._cfg.symbol, price, snap.ts_ms)

    async def step(self) -> bool:
        """一次节拍：必要时轮询兜底，然后在满足最小间隔且有新价时推一条。返回是否推送成功。"""
        now_ms = self._clock.now_ms()
        stale = self._stream_stale(now_ms)
        self._set_polling(stale)
        if stale:
            await self._poll(now_ms)
        latest = self._latest
        if latest is None or latest == self._pushed:
            return False
        min_gap_ms = self._cfg.push_interval_s * _MS_PER_S
        if self._pushed_at_ms is not None and now_ms - self._pushed_at_ms < min_gap_ms:
            return False
        self._pushed, self._pushed_at_ms = latest, now_ms
        self.pushes += 1
        tick = PriceTick(symbol=latest.symbol, price=latest.price, ts_ms=latest.ts_ms)
        return await self._publisher.publish_price(tick)

    # ------------------------------------------------------------ 常驻任务
    async def _consume(self) -> None:
        if self._stream is None:
            return
        while True:
            try:
                async for tick in self._stream.ticks(self._cfg.symbol):
                    self.on_tick(tick)
                _log.warning("price_stream_ended")
            except Exception:  # 流不该向外抛异常；真抛了就重启
                _log.exception("price_stream_crashed")
            await self._sleep(self._cfg.restart_s)

    async def run(self) -> None:
        """常驻直到被取消：后台收价，前台每 `push_interval_s` 一个节拍。"""
        consumer = asyncio.ensure_future(self._consume())
        try:
            while True:
                try:
                    await self.step()
                except Exception:  # 推价出任何问题都不许让任务死掉
                    _log.exception("price_step_failed")
                await self._sleep(self._cfg.push_interval_s)
        finally:
            consumer.cancel()
            await asyncio.gather(consumer, return_exceptions=True)
            _log.info("price_pump_stopped", pushes=self.pushes)
