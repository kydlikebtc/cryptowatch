"""一段预先读好的历史：重建、补算、历史回放按时刻从里面切出 `Frame`。

**绝不读未来**是这里唯一要守住的事：`frame(t)` 给出的每一样东西都只含 `t` 之前已收盘 / 已采到的
数据——聚合条按 `close_ms ≤ min(t, 该序列 t 时刻最后一根已收盘 1m 条的收盘时刻)` 切（与线上的
`closed_until` 同一条规则），高周期历史按 `close_ms ≤ t`，快照类按 `ts_ms ≤ t`。
聚合只做一次（对全量 1m 条），之后只做二分切片：一个桶的内容只取决于它自己的 1m 条，而它们在
桶收盘时都已收盘，所以「全量聚合再按收盘时刻切」与「把数据截到 t 再聚合」逐条相同。
"""

from __future__ import annotations

from array import array
from bisect import bisect_left, bisect_right
from collections.abc import Mapping
from dataclasses import dataclass, field

from common.logging import get_logger
from market.calc._bars import aggregate_bars, from_htf, merge_history
from market.domain import Bar1m, DvolPoint, HtfInterval, MarketKind, OiSnap, Venue
from market.domain_p2 import BarAgg, Timeframe
from market.ports import Store
from market.rules.structure_model import StructureRules
from market.runtime.p2.frames import (
    MINUTE_MS,
    PERP,
    Frame,
    SeriesKey,
    daily_dvol,
    oi_window_ms,
    series_plan,
)

__all__ = ["History", "HistoryParams", "load_history"]

_log = get_logger(__name__)
_HTF_TIMEFRAMES: tuple[HtfInterval, ...] = ("1d", "1w")
_ALL_ROWS = 1_000_000


@dataclass(frozen=True, slots=True)
class HistoryParams:
    """读历史的参数。

    Attributes:
        end_ms: 只读 `open_ms < end_ms`（快照类 `ts_ms < end_ms`）的数据。
        price_fresh_ms: 现价取最近一根已收盘 1m 条的收盘价；它比步进时刻早超过这么久就算没有现价。
        dvol_stale_ms: 最新 DVOL 点早于步进时刻超过这么久就算没有（历史里多为日度点）。
    """

    end_ms: int
    price_fresh_ms: int
    dvol_stale_ms: int


@dataclass(frozen=True, slots=True)
class _Agg:
    """一条聚合序列及其收盘时刻索引。"""

    bars: tuple[BarAgg, ...]
    closes: tuple[int, ...]

    @classmethod
    def of(cls, bars: tuple[BarAgg, ...]) -> _Agg:
        return cls(bars, tuple(bar.close_ms for bar in bars))

    def until(self, until_ms: int) -> tuple[BarAgg, ...]:
        """`close_ms ≤ until_ms` 的条。"""
        return self.bars[: bisect_right(self.closes, until_ms)]


@dataclass(slots=True)
class History:
    """读好的历史。除 1D / 1W 拼接结果的小缓存外不可变。

    Attributes:
        opens: 各 1m 序列的开盘时刻（升序）；`closed_until` 规则与数据范围用。
        primary_closes: 主序列每根 1m 条的收盘价，与 `opens[主序列]` 一一对应（回放里的现价）。
        aggs: `(场所, 市场, 周期) -> 由 1m 聚合出的全部已收盘条`。
        htf: 主序列的高周期历史（场所接口来的日 / 周线），只用来补 1m 覆盖不到的更早部分。
        oi / oi_times: 各场所的 OI 快照与其时刻索引。
        dvol: 全部 DVOL 点，升序。
    """

    store: Store
    symbol: str
    rules: StructureRules
    params: HistoryParams
    opens: Mapping[SeriesKey, array[int]]
    primary_closes: array[float]
    aggs: Mapping[tuple[Venue, MarketKind, Timeframe], _Agg]
    htf: Mapping[Timeframe, _Agg]
    oi: Mapping[Venue, tuple[OiSnap, ...]]
    oi_times: Mapping[Venue, tuple[int, ...]]
    dvol: tuple[DvolPoint, ...]
    _merged: dict[Timeframe, tuple[int, int, tuple[BarAgg, ...]]] = field(default_factory=dict)

    @property
    def _primary(self) -> SeriesKey:
        return (self.rules.primary.venue, self.rules.primary.market)

    @property
    def first_ms(self) -> int | None:
        """主序列最早一根 1m 条的开盘时刻；没有数据为 None。"""
        opens = self.opens.get(self._primary)
        return opens[0] if opens else None

    @property
    def last_ms(self) -> int | None:
        """主序列最后一根 1m 条的收盘时刻；没有数据为 None。"""
        opens = self.opens.get(self._primary)
        return opens[-1] + MINUTE_MS if opens else None

    def primary_count(self, start_ms: int, end_ms: int) -> int:
        """主序列 `start_ms ≤ open_ms < end_ms` 的 1m 条数（状态来历里的点数用）。"""
        opens = self.opens.get(self._primary)
        if not opens:
            return 0
        return bisect_left(opens, end_ms) - bisect_left(opens, start_ms)

    def _closed_until(self, key: SeriesKey, t_ms: int) -> int:
        """`min(t, 该序列在 t 时刻最后一根已收盘 1m 条的收盘时刻)`；没有已收盘的条为 0。"""
        opens = self.opens.get(key)
        if not opens:
            return 0
        index = bisect_right(opens, t_ms - MINUTE_MS)
        return min(t_ms, opens[index - 1] + MINUTE_MS) if index else 0

    def _bars(
        self, t_ms: int, venue: Venue, market: MarketKind, timeframe: Timeframe
    ) -> tuple[BarAgg, ...]:
        agg = self.aggs.get((venue, market, timeframe))
        own = () if agg is None else agg.until(self._closed_until((venue, market), t_ms))
        older = self.htf.get(timeframe) if (venue, market) == self._primary else None
        if older is None:
            return own
        early = older.until(t_ms)
        cached = self._merged.get(timeframe)
        if cached is not None and cached[:2] == (len(early), len(own)):
            return cached[2]
        merged = merge_history(early, own)
        self._merged[timeframe] = (len(early), len(own), merged)
        return merged

    def _price(self, t_ms: int) -> float | None:
        opens = self.opens.get(self._primary)
        if not opens:
            return None
        index = bisect_right(opens, t_ms - MINUTE_MS)
        if not index or t_ms - (opens[index - 1] + MINUTE_MS) > self.params.price_fresh_ms:
            return None
        return self.primary_closes[index - 1]

    def _profile_bars(self, t_ms: int, start_ms: int) -> tuple[Bar1m, ...]:
        """箱体起点以来、`t` 之前已收盘的 1m 条（各分布场所的永续）。用到时才从库里读。"""
        end_ms = min(t_ms - MINUTE_MS + 1, self.params.end_ms)
        out: list[Bar1m] = []
        for venue in self.rules.range.profile_venues:
            out.extend(self.store.bars_1m(venue, PERP, self.symbol, start_ms, end_ms))
        return tuple(out)

    def _oi(self, t_ms: int, venue: Venue) -> tuple[OiSnap, ...]:
        snaps, times = self.oi.get(venue, ()), self.oi_times.get(venue, ())
        low = bisect_left(times, t_ms - oi_window_ms(self.rules))
        return snaps[low : bisect_right(times, t_ms)]

    def frame(self, t_ms: int) -> Frame:
        """`t_ms` 时刻能看到的输入。"""
        seen = self.dvol[: bisect_right(self.dvol, t_ms, key=lambda point: point.ts_ms)]
        latest = seen[-1] if seen else None
        if latest is not None and t_ms - latest.ts_ms > self.params.dvol_stale_ms:
            latest = None
        return Frame(
            now_ms=t_ms,
            price=self._price(t_ms),
            bars=lambda venue, market, timeframe: self._bars(t_ms, venue, market, timeframe),
            profile_bars=lambda start_ms: self._profile_bars(t_ms, start_ms),
            oi=lambda venue: self._oi(t_ms, venue),
            dvol=latest,
            dvol_history=daily_dvol(seen, t_ms, self.rules.wave.boosters.dvol_days),
        )


def _load_series(
    store: Store, symbol: str, key: SeriesKey, timeframes: tuple[Timeframe, ...],
    end_ms: int, min_coverage: float,
) -> tuple[tuple[Bar1m, ...], dict[Timeframe, _Agg]]:  # fmt: skip
    venue, market = key
    bars = store.bars_1m(venue, market, symbol, 0, end_ms)
    until_ms = bars[-1].open_ms + MINUTE_MS if bars else 0
    aggs = {
        timeframe: _Agg.of(
            aggregate_bars(bars, timeframe, until_ms=until_ms, min_coverage=min_coverage)
        )
        for timeframe in timeframes
    }
    return bars, aggs


def _load_htf(
    store: Store, symbol: str, rules: StructureRules, end_ms: int
) -> dict[Timeframe, _Agg]:
    primary = rules.primary
    out: dict[Timeframe, _Agg] = {}
    for timeframe in _HTF_TIMEFRAMES:
        rows = store.bars_htf(primary.venue, primary.market, symbol, timeframe, _ALL_ROWS)
        bars = tuple(bar for bar in from_htf(rows) if bar.close_ms <= end_ms)
        if bars:
            out[timeframe] = _Agg.of(bars)
    return out


def load_history(
    store: Store, rules: StructureRules, symbol: str, params: HistoryParams
) -> History:
    """把库里 `params.end_ms` 之前的历史读进内存并聚合好（同步，较慢；在工作线程里调用）。

    1m 条逐条序列读入、聚合完即丢，只留开盘时刻索引（和主序列的收盘价）：几个月的 1m 条对象
    同时留在内存里要占几百兆。
    """
    opens: dict[SeriesKey, array[int]] = {}
    aggs: dict[tuple[Venue, MarketKind, Timeframe], _Agg] = {}
    primary_closes: array[float] = array("d")
    primary: SeriesKey = (rules.primary.venue, rules.primary.market)
    for key, timeframes in series_plan(rules).items():
        bars, by_tf = _load_series(
            store, symbol, key, timeframes, params.end_ms, rules.bars.min_coverage
        )
        opens[key] = array("q", (bar.open_ms for bar in bars))
        aggs.update({(key[0], key[1], timeframe): agg for timeframe, agg in by_tf.items()})
        if key == primary:
            primary_closes = array("d", (bar.close for bar in bars))
    oi = {venue: store.oi_snaps(venue, symbol, 0, params.end_ms) for venue in rules.traps.venues}
    history = History(
        store=store,
        symbol=symbol,
        rules=rules,
        params=params,
        opens=opens,
        primary_closes=primary_closes,
        aggs=aggs,
        htf=_load_htf(store, symbol, rules, params.end_ms),
        oi=oi,
        oi_times={venue: tuple(snap.ts_ms for snap in snaps) for venue, snaps in oi.items()},
        dvol=store.dvol_points(symbol, 0, params.end_ms),
    )
    _log.info(
        "p2_history_loaded",
        symbol=symbol,
        end_ms=params.end_ms,
        first_ms=history.first_ms,
        last_ms=history.last_ms,
        bars_1m={f"{venue}.{market}": len(series) for (venue, market), series in opens.items()},
        htf={timeframe: len(agg.bars) for timeframe, agg in history.htf.items()},
        oi={venue: len(snaps) for venue, snaps in oi.items()},
        dvol=len(history.dvol),
    )
    return history
