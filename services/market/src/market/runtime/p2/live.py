"""线上每轮的 `Frame`：从库里现读，1m 条与聚合结果都走进程内的增量缓存。只在计算线程里用。"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable
from dataclasses import dataclass, field

from common.logging import get_logger
from market.calc._bars import closed_until, from_htf, merge_history
from market.domain import Bar1m, DvolPoint, HtfInterval, MarketKind, OiSnap, Venue
from market.domain_p2 import BarAgg, Timeframe
from market.ports import Store
from market.rules.structure_model import StructureRules
from market.runtime.barcache import BarCache
from market.runtime.p2.aggcache import AggCache
from market.runtime.p2.frames import (
    DAY_MS,
    MINUTE_MS,
    PERP,
    Frame,
    SeriesKey,
    daily_dvol,
    oi_window_ms,
)

__all__ = ["LiveFrames", "LiveParams"]

_log = get_logger(__name__)
_HTF_TIMEFRAMES: tuple[HtfInterval, ...] = ("1d", "1w")


def _open_ms(bar: Bar1m) -> int:
    return bar.open_ms


@dataclass(frozen=True, slots=True)
class LiveParams:
    """线上取数的参数。

    Attributes:
        perp_start_ms: 给出某一时刻永续 1m 条的读取起点。与 P1 结构块用同一个起点，
            两边才能共用 `BarCache` 里的同一份数据（起点不同会互相把对方的缓存截掉、反复重读）。
        side_window_days: 现货等只有 P2 用的序列读多少天（对齐到 UTC 日，起点一天才动一次）。
        htf_limits: 主序列日线 / 周线各读最近多少根高周期 K 线，用来补 1m 覆盖不到的更早历史。
        dvol_stale_ms: 最新 DVOL 点超过这么久就算没有。
    """

    perp_start_ms: Callable[[int], int]
    side_window_days: int
    htf_limits: dict[HtfInterval, int]
    dvol_stale_ms: int


@dataclass(slots=True)
class LiveFrames:
    """线上的取数器。`bars` 与 P1 共用；聚合缓存与日度 DVOL 缓存是自己的。"""

    store: Store
    rules: StructureRules
    symbol: str
    bars: BarCache
    params: LiveParams
    _agg: AggCache = field(default_factory=AggCache)
    _dvol_day: tuple[int, tuple[DvolPoint, ...]] | None = None

    def __post_init__(self) -> None:
        # 聚合缓存盯住的尾部要与 1m 缓存每轮重读的那一段一样长（评审 L-07）
        self._agg = AggCache(tail_bars=self.bars.reread_min)

    def _start_ms(self, market: MarketKind, now_ms: int) -> int:
        if market == PERP:
            return self.params.perp_start_ms(now_ms)
        return (now_ms // DAY_MS - self.params.side_window_days) * DAY_MS

    def _htf(self, timeframe: Timeframe, now_ms: int) -> tuple[BarAgg, ...]:
        """主序列的高周期历史（只取已收盘的）；没有或读不出为空。"""
        primary = self.rules.primary
        for interval in _HTF_TIMEFRAMES:
            if interval != timeframe:
                continue
            rows = self.store.bars_htf(
                primary.venue,
                primary.market,
                self.symbol,
                interval,
                self.params.htf_limits[interval],
            )
            return tuple(bar for bar in from_htf(rows) if bar.close_ms <= now_ms)
        return ()

    def _dvol_history(self, now_ms: int) -> tuple[DvolPoint, ...]:
        """近 `dvol_days` 天的日度 DVOL；只含已结束的自然日，所以一天只读一次库。"""
        today = now_ms // DAY_MS
        if self._dvol_day is not None and self._dvol_day[0] == today and self._dvol_day[1]:
            return self._dvol_day[1]
        days = self.rules.wave.boosters.dvol_days
        start_ms = (today - int(days) - 1) * DAY_MS
        points = self.store.dvol_points(self.symbol, start_ms, today * DAY_MS + 1)
        history = daily_dvol(points, now_ms, days)
        self._dvol_day = (today, history)
        _log.debug("p2_dvol_history_read", day=today, points=len(points), daily=len(history))
        return history

    def _dvol(self, now_ms: int) -> DvolPoint | None:
        point = self.store.latest_dvol(self.symbol)
        if point is None or point.ts_ms > now_ms:
            return None
        return point if now_ms - point.ts_ms <= self.params.dvol_stale_ms else None

    def frame(self, now_ms: int, price: float | None) -> Frame:
        """本轮的输入视图。同一轮里每条 1m 序列只读一次库。"""
        primary: SeriesKey = (self.rules.primary.venue, self.rules.primary.market)
        end_ms = now_ms + MINUTE_MS  # 与 P1 的取数右端点一致（交易所时间可能略快于本机）
        memo: dict[SeriesKey, tuple[Bar1m, ...]] = {}

        def series(venue: Venue, market: MarketKind) -> tuple[Bar1m, ...]:
            key = (venue, market)
            if key not in memo:
                start_ms = self._start_ms(market, now_ms)
                memo[key] = self.bars.window(venue, market, self.symbol, start_ms, end_ms)
            return memo[key]

        def bars(venue: Venue, market: MarketKind, timeframe: Timeframe) -> tuple[BarAgg, ...]:
            raw = series(venue, market)
            own = self._agg.aggregate(
                raw,
                timeframe,
                until_ms=closed_until(raw, now_ms),
                min_coverage=self.rules.bars.min_coverage,
            )
            if (venue, market) != primary:
                return own
            older = self._htf(timeframe, now_ms)
            return merge_history(older, own) if older else own

        def profile_bars(start_ms: int) -> tuple[Bar1m, ...]:
            out: list[Bar1m] = []
            for venue in self.rules.range.profile_venues:
                raw = series(venue, PERP)
                low = bisect_left(raw, start_ms, key=_open_ms)
                out.extend(raw[low : bisect_right(raw, now_ms - MINUTE_MS, key=_open_ms)])
            return tuple(out)

        def oi(venue: Venue) -> tuple[OiSnap, ...]:
            start_ms = now_ms - oi_window_ms(self.rules)
            return self.store.oi_snaps(venue, self.symbol, start_ms, now_ms + 1)

        return Frame(
            now_ms=now_ms,
            price=price,
            bars=bars,
            profile_bars=profile_bars,
            oi=oi,
            dvol=self._dvol(now_ms),
            dvol_history=self._dvol_history(now_ms),
        )
