"""长回放的输入视图：由研究库导出的 K 线与点序列构造 P2 的 `Frame`。

与行情库历史（`market.runtime.p2.history.History`）的切片规则相同，**绝不读未来**：
聚合条按 `close_ms ≤ t`，OI 与 DVOL 按可得时刻 `≤ t`；现价取最近一根已收盘 15m 条的收盘价。
一个桶的内容只取决于它自己的 15m / 1h 条，所以「全量聚合再按收盘时刻切」与「截到 t 再聚合」相同。

两处与行情库历史不同：

- 没有 1 分钟条，`profile_bars` 恒为空，箱内成交量分布（`poc / vah / val`）因此是 null；
- 每条序列只给最近一段（长度见 `keep_windows`）。计算器只看状态与最近的基线窗口，给全量结果相同
  （有测试守住），但它们会把传进来的条从头扫一遍，六年的条每一步都全给就跑不完。
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from common.logging import get_logger
from market.calc._bars import bucket_start
from market.domain import Bar1m, DvolPoint, MarketKind, OiSnap, Venue
from market.domain_p2 import TIMEFRAME_MS, BarAgg, Timeframe
from market.p4._exchange_io import ExchangeFileError, Export
from market.rules.structure_model import StructureRules
from market.runtime.p2.frames import DAY_MS, MINUTE_MS, Frame, daily_dvol, oi_window_ms, series_plan
from market.runtime.p2.snapshot import snapshot_days
from market.runtime.tuning import Tuning
from market.sentinel.types import EngineCfg
from quant.exchange import SeriesFile
from quant.series import Bar

__all__ = [
    "BarKey",
    "Freshness",
    "LongFrames",
    "LongSeries",
    "build_series",
    "fold_bars",
    "is_needed",
    "keep_windows",
    "needed_by",
]

_log = get_logger(__name__)
_BASE_TIMEFRAMES: Final[tuple[Timeframe, ...]] = ("15m", "1h")
_WINDOW_MARGIN_DAYS: Final = 15.0
_OI_PREFIX: Final = "oi_base:"
_DVOL: Final = "dvol"

BarKey = tuple[Venue, MarketKind, Timeframe]


@dataclass(frozen=True, slots=True)
class LongSeries:
    """长回放要用的全部序列。

    Attributes:
        symbol / data_hash / to_ms: 取自导出清单。
        bars: 已收盘条，升序；4h / 1d / 1w 由 1h 聚合。
        oi: 场所 → 单边 OI 快照，升序；没有历史的场所不在里面。
        dvol: DVOL 点，升序。
        dev_end_ms: 清单里登记的开发区终点；早先的导出没有，为 None。
    """

    symbol: str
    data_hash: str
    to_ms: int
    bars: Mapping[BarKey, tuple[BarAgg, ...]]
    oi: Mapping[Venue, tuple[OiSnap, ...]]
    dvol: tuple[DvolPoint, ...]
    dev_end_ms: int | None = None


@dataclass(frozen=True, slots=True)
class Freshness:
    """现价与 DVOL 的最大年龄，毫秒；超过就算没有。取值与历史回放用同一份调参。"""

    price_ms: int
    dvol_ms: int

    @classmethod
    def of(cls, tuning: Tuning) -> Freshness:
        """由运行时调参得到。"""
        hour_ms = 60 * MINUTE_MS
        return cls(
            tuning.p2_price_fresh_min * MINUTE_MS, round(tuning.p2_history_dvol_stale_h * hour_ms)
        )


# ---------------------------------------------------------------- 由导出构造
def needed_by(rules: StructureRules) -> frozenset[str]:
    """长回放会读的序列标识：K 线为 `场所.市场.周期`，点为序列名。"""
    bars = {
        f"{venue}.{market}.{timeframe}"
        for venue, market in series_plan(rules)
        for timeframe in _BASE_TIMEFRAMES
    }
    return frozenset({*bars, *(f"{_OI_PREFIX}{v}" for v in rules.traps.venues), _DVOL})


def is_needed(entry: SeriesFile, needed: frozenset[str]) -> bool:
    """清单里的这一项要不要读。"""
    name = entry.metric or f"{entry.venue}.{entry.market}.{entry.tf}"
    return name in needed


def fold_bars(
    bars: Sequence[BarAgg], timeframe: Timeframe, min_coverage: float
) -> tuple[BarAgg, ...]:
    """把较小周期的条聚合成 `timeframe`，规则同 `calc._bars.aggregate_bars`：

    桶内一根都没有或覆盖的分钟数低于 `min_coverage` 的不产出；有一根缺买卖量，整桶就没有买卖量。
    """
    length_min = TIMEFRAME_MS[timeframe] // MINUTE_MS
    buckets: dict[int, list[BarAgg]] = {}
    for bar in bars:
        buckets.setdefault(bucket_start(bar.open_ms, timeframe), []).append(bar)
    folded = (_fold(chunk, timeframe, start) for start, chunk in buckets.items())
    return tuple(bar for bar in folded if bar.minutes >= min_coverage * length_min)


def _fold(chunk: Sequence[BarAgg], timeframe: Timeframe, start_ms: int) -> BarAgg:
    first, last = chunk[0], chunk[-1]
    flow = all(bar.net_base is not None for bar in chunk)
    return BarAgg(
        venue=first.venue, market=first.market, symbol=first.symbol, timeframe=timeframe,
        open_ms=start_ms, open=first.open, high=max(bar.high for bar in chunk),
        low=min(bar.low for bar in chunk), close=last.close,
        vol_base=sum(bar.vol_base for bar in chunk),
        buy_base=sum(bar.buy_base or 0.0 for bar in chunk) if flow else None,
        sell_base=sum(bar.sell_base or 0.0 for bar in chunk) if flow else None,
        minutes=sum(bar.minutes for bar in chunk),
    )  # fmt: skip


def _convert(
    bars: Sequence[Bar], venue: Venue, market: MarketKind, symbol: str, timeframe: Timeframe
) -> tuple[BarAgg, ...]:
    """交易所历史 K 线视为无缺口：`minutes` 记满。"""
    minutes = TIMEFRAME_MS[timeframe] // MINUTE_MS
    return tuple(
        BarAgg(
            venue, market, symbol, timeframe, bar.open_ms, bar.open, bar.high, bar.low, bar.close,
            bar.vol_base, bar.buy_base, bar.sell_base, minutes,
        )
        for bar in bars
    )  # fmt: skip


def _series_bars(
    export: Export, venue: Venue, market: MarketKind, timeframes: Sequence[Timeframe],
    min_coverage: float,
) -> dict[BarKey, tuple[BarAgg, ...]]:  # fmt: skip
    """一条序列要的各周期。15m 只来自导出；1h 优先用导出的，没有就由 15m 聚合；更大的由 1h 聚合。"""
    symbol = export.manifest.symbol
    quarters = _convert(export.bars.get((venue, market, "15m"), ()), venue, market, symbol, "15m")
    native = export.bars.get((venue, market, "1h"), ())
    hours = (
        _convert(native, venue, market, symbol, "1h")
        if native
        else fold_bars(quarters, "1h", min_coverage)
    )
    ready: dict[Timeframe, tuple[BarAgg, ...]] = {"15m": quarters, "1h": hours}
    return {
        (venue, market, tf): ready[tf] if tf in ready else fold_bars(hours, tf, min_coverage)
        for tf in timeframes
    }


def _oi_snaps(
    export: Export, venue: Venue, quarters: Sequence[BarAgg], closes: Sequence[int]
) -> tuple[OiSnap, ...]:
    """OI 点 → 快照。美元口径按当时的主序列收盘价折算；早于第一根 K 线的点用不上，丢掉。"""
    out: list[OiSnap] = []
    for point in export.points.get(f"{_OI_PREFIX}{venue}", ()):
        index = bisect_right(closes, point.avail_ms)
        if point.value is None or not index:
            continue
        usd = point.value * quarters[index - 1].close
        out.append(OiSnap(venue, export.manifest.symbol, point.avail_ms, point.value, usd))
    return tuple(out)


def build_series(export: Export, rules: StructureRules) -> LongSeries:
    """导出目录 → P2 用的序列。

    Raises:
        ExchangeFileError: 没有主序列（币安永续）的 15m 条，回放无从谈起。
    """
    bars: dict[BarKey, tuple[BarAgg, ...]] = {}
    for (venue, market), timeframes in series_plan(rules).items():
        found = _series_bars(export, venue, market, timeframes, rules.bars.min_coverage)
        bars.update({key: series for key, series in found.items() if series})
    primary = rules.primary
    quarters = bars.get((primary.venue, primary.market, "15m"), ())
    if not quarters:
        raise ExchangeFileError(f"导出里没有主序列 {primary.venue}.{primary.market} 的 15m K 线")
    closes = [bar.close_ms for bar in quarters]
    oi = {v: snaps for v in rules.traps.venues if (snaps := _oi_snaps(export, v, quarters, closes))}
    symbol = export.manifest.symbol
    dvol = tuple(
        DvolPoint(symbol, point.avail_ms, point.value)
        for point in export.points.get(_DVOL, ())
        if point.value is not None
    )
    _log.info(
        "long_series_ready", symbol=symbol, first_ms=quarters[0].open_ms,
        last_ms=quarters[-1].close_ms, dvol=len(dvol),
        bars={".".join(key): len(series) for key, series in bars.items()},
        oi={venue: len(snaps) for venue, snaps in oi.items()},
    )  # fmt: skip
    return LongSeries(
        symbol, export.manifest.data_hash, export.manifest.to_ms,
        MappingProxyType(bars), MappingProxyType(oi), dvol, export.manifest.dev_end_ms,
    )  # fmt: skip


# ---------------------------------------------------------------- 按时刻切片
def keep_windows(
    rules: StructureRules, cfg: EngineCfg, tuning: Tuning
) -> Mapping[Timeframe, int]:  # fmt: skip
    """各周期给计算器看多长的历史，毫秒。

    15m / 1h / 4h：规则里最长的基线天数再加 15 天余量；1d / 1w：与线上保有的根数相同。
    """
    days = max(
        rules.breakout.vol_base_days, rules.divergence.vol_base_days, rules.traps.vol_base_days,
        rules.traps.oi_base_days, rules.wave.boosters.base_days, snapshot_days(cfg),
    )  # fmt: skip
    recent = round((days + _WINDOW_MARGIN_DAYS) * DAY_MS)
    return {
        "15m": recent, "1h": recent, "4h": recent,
        "1d": tuning.p2_htf_1d_limit * TIMEFRAME_MS["1d"],
        "1w": tuning.p2_htf_1w_limit * TIMEFRAME_MS["1w"],
    }  # fmt: skip


class _Track:
    """一条聚合序列的游标：同一根最新条之内反复取，返回同一个切片。"""

    def __init__(self, bars: tuple[BarAgg, ...], keep_ms: int | None) -> None:
        self._bars = bars
        self._closes = [bar.close_ms for bar in bars]
        self._keep_ms = keep_ms
        self._end = 0
        self._cut: tuple[BarAgg, ...] = ()

    def until(self, t_ms: int) -> tuple[BarAgg, ...]:
        """`close_ms ≤ t_ms` 的条里最近的一段。"""
        end = bisect_right(self._closes, t_ms)
        if end != self._end:
            start = 0
            if end and self._keep_ms is not None:
                start = bisect_left(self._closes, self._closes[end - 1] - self._keep_ms)
            self._end, self._cut = end, self._bars[start:end]
        return self._cut


def _no_profile_bars(_start_ms: int) -> tuple[Bar1m, ...]:
    return ()


class LongFrames:
    """按时刻产出 `Frame`；除切片缓存外不可变。

    Args:
        series: 全部序列。
        rules: 结构规则。
        fresh: 现价与 DVOL 的最大年龄。
        keep_ms: 各周期给多长的历史；None 表示给全量（测试用来对照）。
    """

    def __init__(
        self, series: LongSeries, rules: StructureRules, fresh: Freshness,
        keep_ms: Mapping[Timeframe, int] | None,
    ) -> None:  # fmt: skip
        self._rules = rules
        self._fresh = fresh
        self._tracks = {
            key: _Track(bars, None if keep_ms is None else keep_ms[key[2]])
            for key, bars in series.bars.items()
        }
        self._oi = {venue: (snaps, [s.ts_ms for s in snaps]) for venue, snaps in series.oi.items()}
        self._dvol = series.dvol
        self._dvol_times = [point.ts_ms for point in series.dvol]
        self._dvol_day: tuple[int, tuple[DvolPoint, ...]] | None = None

    def bars(
        self, t_ms: int, venue: Venue, market: MarketKind, timeframe: Timeframe
    ) -> tuple[BarAgg, ...]:
        """该周期 `t_ms` 之前已收盘的条，升序；没有这条序列为空。"""
        track = self._tracks.get((venue, market, timeframe))
        return () if track is None else track.until(t_ms)

    def _price(self, t_ms: int) -> float | None:
        quarters = self.bars(t_ms, self._rules.primary.venue, self._rules.primary.market, "15m")
        if not quarters or t_ms - quarters[-1].close_ms > self._fresh.price_ms:
            return None
        return quarters[-1].close

    def _snaps(self, t_ms: int, venue: Venue) -> tuple[OiSnap, ...]:
        snaps, times = self._oi.get(venue, ((), []))
        low = bisect_left(times, t_ms - oi_window_ms(self._rules))
        return snaps[low : bisect_right(times, t_ms)]

    def _daily_dvol(self, t_ms: int) -> tuple[DvolPoint, ...]:
        """日度 DVOL 只取已结束的日子，一天之内不变，所以一天只算一次。"""
        today = t_ms // DAY_MS
        if self._dvol_day is None or self._dvol_day[0] != today:
            days = self._rules.wave.boosters.dvol_days
            low = bisect_left(self._dvol_times, round((today - days - 1) * DAY_MS))
            seen = self._dvol[low : bisect_right(self._dvol_times, today * DAY_MS)]
            self._dvol_day = (today, daily_dvol(seen, t_ms, days))
        return self._dvol_day[1]

    def frame(self, t_ms: int) -> Frame:
        """`t_ms` 时刻能看到的输入。"""
        index = bisect_right(self._dvol_times, t_ms)
        latest = self._dvol[index - 1] if index else None
        if latest is not None and t_ms - latest.ts_ms > self._fresh.dvol_ms:
            latest = None
        return Frame(
            now_ms=t_ms,
            price=self._price(t_ms),
            bars=lambda venue, market, timeframe: self.bars(t_ms, venue, market, timeframe),
            profile_bars=_no_profile_bars,
            oi=lambda venue: self._snaps(t_ms, venue),
            dvol=latest,
            dvol_history=self._daily_dvol(t_ms),
        )
