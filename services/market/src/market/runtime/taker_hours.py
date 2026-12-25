"""OKX 永续的官方小时主动买卖量：给持仓归因补上逐分钟不齐的小时。

逐分钟的主动买卖量来自成交流，断线、重启那几分钟就没有；交易所公布的小时值不受影响。所以只在某个
小时的分钟不齐时才去取，写库前核对两次：该小时的买卖合计与 60 根 1m K 线的成交量比，同一批里逐分钟
齐全的小时两边各比一次（买卖两列弄反也查得出来）。用哪一个由计算那一侧定：分钟够就用分钟的。

交易所会先挂出没收全的数，过一阵才补全（OKX 实测有一次到整点后 18 分钟）。
所以刚结束的那个小时合计偏少时当作还没公布：不写、不拿它当对照，过几分钟再取。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from typing import Final, Protocol

from common.clock import Clock
from common.logging import get_logger
from market.domain import Bar1m, FlowHour, MarketKind, Venue
from market.domain_p6 import TakerHour
from market.ports_p6 import TakerHourSource, TakerHourStore
from market.runtime.sources import Sources
from market.runtime.tuning import HOUR_MS, MINUTE_MS

__all__ = ["TakerHourFiller", "build_taker_hour_filler"]

_log = get_logger(__name__)
_MARKET: Final[MarketKind] = "perp"
_LOOKBACK_HOURS: Final = 25
"""归因看最近 24 个整点小时，多留一个。"""
_MINUTES: Final = HOUR_MS // MINUTE_MS
_MAX_DEV_PCT: Final = 1.0
_NOT_PUBLISHED_RETRY_MS: Final = 10 * MINUTE_MS
_SETTLE_MS: Final = HOUR_MS
"""一个小时结束后多久之内，合计偏少算「还没收全」；再久就算口径对不上。"""
_REJECTED_RETRY_MS: Final = HOUR_MS
_ERROR_CHARS: Final = 200


class HourStore(TakerHourStore, Protocol):
    """用到的读写：官方小时值之外，还要逐分钟的数据来核对。"""

    def bars_1m(
        self, venue: Venue, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[Bar1m, ...]: ...

    def flow_hours(
        self, venue: Venue, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[FlowHour, ...]: ...


def _dev_pct(diff: float, base: float) -> float:
    if base <= 0:
        return 0.0 if diff == 0 else 100.0
    return round(diff / base * 100.0, 6)


def _against_minutes(
    hours: Sequence[TakerHour], minutes: Mapping[int, FlowHour]
) -> tuple[int, float | None]:
    """与逐分钟齐全的小时比：比了几个小时、买卖两侧偏差之和占合计的百分比（没有可比的为 None）。"""
    pairs = [
        (hour, flow)
        for hour in hours
        if (flow := minutes.get(hour.open_ms)) is not None and flow.minutes == _MINUTES
    ]
    if not pairs:
        return 0, None
    diff = sum(
        abs(hour.buy_base - flow.buy_base) + abs(hour.sell_base - flow.sell_base)
        for hour, flow in pairs
    )
    return len(pairs), _dev_pct(diff, sum(flow.buy_base + flow.sell_base for _, flow in pairs))


def _unsettled(
    hours: Sequence[TakerHour], volumes: Mapping[int, float], now_ms: int
) -> dict[int, float]:
    """刚结束、合计又比 K 线成交量少出容差的小时 → 少了百分之几。"""
    found: dict[int, float] = {}
    for hour in hours:
        volume = volumes.get(hour.open_ms)
        if volume is None or now_ms >= hour.open_ms + HOUR_MS + _SETTLE_MS:
            continue
        dev = _dev_pct(volume - hour.buy_base - hour.sell_base, volume)
        if dev > _MAX_DEV_PCT:
            found[hour.open_ms] = dev
    return found


class TakerHourFiller:
    """一家永续场所的小时值补缺任务。"""

    def __init__(
        self,
        source: TakerHourSource,
        venue: Venue,
        store: HourStore,
        symbol: str,
        clock: Clock,
        *,
        interval_s: float = 60.0,
    ) -> None:
        self._source = source
        self._venue = venue
        self._store = store
        self._symbol = symbol
        self._clock = clock
        self._interval_s = interval_s
        self._retry_ms: dict[int, int] = {}

    async def run(self, stop: asyncio.Event) -> None:
        """循环到 `stop` 置位。"""
        while not stop.is_set():
            await self.step()
            try:
                await asyncio.wait_for(stop.wait(), timeout=self._interval_s)
            except TimeoutError:
                continue

    async def step(self) -> int:
        """看一遍近 25 小时，缺的补上，返回写了几个小时。不抛异常（任务被取消除外）。"""
        now_ms = self._clock.now_ms()
        end_ms = now_ms - now_ms % HOUR_MS
        start_ms = end_ms - _LOOKBACK_HOURS * HOUR_MS
        wanted: tuple[int, ...] = ()
        try:
            minutes = self._minutes(start_ms, end_ms)
            volumes = self._volumes(start_ms, end_ms)
            wanted = self._wanted(minutes, volumes, start_ms, end_ms, now_ms)
            if not wanted:
                return 0
            fetched = await self._source.fetch_taker_hours(self._symbol, start_ms, end_ms)
            hours = self._settled(fetched, volumes, now_ms)
            return self._store_checked(hours, wanted, minutes, volumes, now_ms)
        except Exception as exc:  # 拿不到就少一个小时的归因，不影响别的
            self._postpone(wanted, now_ms + _NOT_PUBLISHED_RETRY_MS)
            _log.warning(
                "taker_hours_failed", venue=self._venue, error=type(exc).__name__,
                detail=str(exc)[:_ERROR_CHARS],
            )  # fmt: skip
            return 0

    def _minutes(self, start_ms: int, end_ms: int) -> dict[int, FlowHour]:
        flows = self._store.flow_hours(self._venue, _MARKET, self._symbol, start_ms, end_ms)
        return {flow.open_ms: flow for flow in flows}

    def _volumes(self, start_ms: int, end_ms: int) -> dict[int, float]:
        """1m K 线齐全的小时 → 成交量合计。"""
        bars = self._store.bars_1m(self._venue, _MARKET, self._symbol, start_ms, end_ms)
        grouped: dict[int, list[float]] = {}
        for bar in bars:
            grouped.setdefault(bar.open_ms - bar.open_ms % HOUR_MS, []).append(bar.vol_base)
        return {open_ms: sum(vols) for open_ms, vols in grouped.items() if len(vols) == _MINUTES}

    def _wanted(
        self,
        minutes: Mapping[int, FlowHour],
        volumes: Mapping[int, float],
        start_ms: int,
        end_ms: int,
        now_ms: int,
    ) -> tuple[int, ...]:
        """K 线齐全、逐分钟不齐、库里还没有小时值、也没在歇息的小时。"""
        have = {
            hour.open_ms
            for hour in self._store.taker_hours(
                self._venue, _MARKET, self._symbol, start_ms, end_ms
            )
        }
        latest = now_ms + _REJECTED_RETRY_MS  # 再晚就是时钟往回跳过，不认
        self._retry_ms = {h: at for h, at in self._retry_ms.items() if now_ms < at <= latest}
        return tuple(
            open_ms
            for open_ms in range(start_ms, end_ms, HOUR_MS)
            if open_ms in volumes
            and (open_ms not in minutes or minutes[open_ms].minutes < _MINUTES)
            and open_ms not in have
            and open_ms not in self._retry_ms
        )

    def _postpone(self, hours: Sequence[int], retry_ms: int) -> None:
        self._retry_ms = {**self._retry_ms, **dict.fromkeys(hours, retry_ms)}

    def _settled(
        self, hours: Sequence[TakerHour], volumes: Mapping[int, float], now_ms: int
    ) -> tuple[TakerHour, ...]:
        """去掉还没收全的；它们随后按「没公布」安排重取。"""
        partial = _unsettled(hours, volumes, now_ms)
        if partial:
            _log.info("taker_hours_unsettled", venue=self._venue,
                      dev_pct={str(open_ms): dev for open_ms, dev in partial.items()},
                      retry_min=_NOT_PUBLISHED_RETRY_MS // MINUTE_MS)  # fmt: skip
        return tuple(hour for hour in hours if hour.open_ms not in partial)

    def _store_checked(
        self,
        hours: Sequence[TakerHour],
        wanted: Sequence[int],
        minutes: Mapping[int, FlowHour],
        volumes: Mapping[int, float],
        now_ms: int,
    ) -> int:
        compared, dev_pct = _against_minutes(hours, minutes)
        if dev_pct is not None and dev_pct > _MAX_DEV_PCT:
            self._postpone(wanted, now_ms + _REJECTED_RETRY_MS)
            _log.warning(
                "taker_hours_rejected", venue=self._venue, compared_hours=compared,
                compared_dev_pct=dev_pct, reason="与逐分钟齐全的小时对不上，整批不写",
            )  # fmt: skip
            return 0
        found = {hour.open_ms: hour for hour in hours if hour.open_ms in wanted}
        off = {
            open_ms: dev
            for open_ms, hour in found.items()
            if (
                dev := _dev_pct(
                    abs(hour.buy_base + hour.sell_base - volumes[open_ms]), volumes[open_ms]
                )
            )
            > _MAX_DEV_PCT
        }
        if off:
            self._postpone(tuple(off), now_ms + _REJECTED_RETRY_MS)
            _log.warning("taker_hours_off_volume", venue=self._venue, dev_pct=off)
        absent = tuple(open_ms for open_ms in wanted if open_ms not in found)
        self._postpone(absent, now_ms + _NOT_PUBLISHED_RETRY_MS)
        good = tuple(hour for open_ms, hour in found.items() if open_ms not in off)
        if good:
            self._store.upsert_taker_hours(good)
            _log.info(
                "taker_hours_stored", venue=self._venue, hours=[hour.open_ms for hour in good],
                minutes_present=[
                    minutes[hour.open_ms].minutes if hour.open_ms in minutes else 0
                    for hour in good
                ],
                compared_hours=compared, compared_dev_pct=dev_pct, not_published=len(absent),
            )  # fmt: skip
        return len(good)


def build_taker_hour_filler(
    sources: Sources, store: HourStore, symbol: str, clock: Clock
) -> TakerHourFiller | None:
    """有哪家公布小时主动买卖量就给它装一个；没有返回 None。"""
    for collector in sources.rest:
        if isinstance(collector, TakerHourSource):
            return TakerHourFiller(collector, collector.venue, store, symbol, clock)
    return None
