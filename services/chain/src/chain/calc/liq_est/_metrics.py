"""校准的样本外指标（规格 7.4）：桶级 Spearman 与带级命中提升。"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from itertools import accumulate
from typing import Final

from chain.calc.liq_est._chart import build_chart, top_bands
from chain.calc.liq_est._engine import STEP_MS
from chain.calc.liq_est._sample import SIDES, Actuals, Snapshot
from chain.calc.liq_est.types import Bucket5m
from chain.rules import LiqEstRules
from contract import CexVenue, PositionSide

__all__ = ["PricePath", "band_lift", "day_ranges_pct", "new_extremes", "spearman"]

_MINUTE_MS: Final = 60_000
_HOUR_MS: Final = 3_600_000
_DAY_MS: Final = 24 * _HOUR_MS
_PCT: Final = 100.0
_MIN_PAIRS: Final = 3

Draw = Callable[[], float]


@dataclass(frozen=True, slots=True)
class PricePath:
    """拟合场所的 5 分钟高低点，升序。"""

    opens: tuple[int, ...]
    highs: tuple[float, ...]
    lows: tuple[float, ...]

    @classmethod
    def of(cls, buckets: Sequence[Bucket5m], venue: CexVenue) -> PricePath:
        """取某所的桶。"""
        own = [bucket for bucket in buckets if bucket.venue == venue]
        return cls(
            tuple(b.open_ms for b in own), tuple(b.high for b in own), tuple(b.low for b in own)
        )


def spearman(left: Sequence[float], right: Sequence[float]) -> float | None:
    """秩相关系数（同值取平均秩）；样本少于 3 对、或一侧没有差异时为 None。"""
    if len(left) != len(right) or len(left) < _MIN_PAIRS:
        return None
    a, b = _ranks(left), _ranks(right)
    mean = (len(a) + 1) / 2
    cov = math.fsum((x - mean) * (y - mean) for x, y in zip(a, b, strict=True))
    spread = math.sqrt(
        math.fsum((x - mean) ** 2 for x in a) * math.fsum((y - mean) ** 2 for y in b)
    )
    return max(-1.0, min(1.0, cov / spread)) if spread > 0 else None


def _ranks(values: Sequence[float]) -> list[float]:
    ordered = sorted(values)
    return [(bisect_left(ordered, v) + 1 + bisect_right(ordered, v)) / 2 for v in values]


def new_extremes(path: PricePath, since_ms: int, until_ms: int) -> list[tuple[int, PositionSide]]:
    """`[since_ms, until_ms)` 内创 24 小时新低（多头）或新高（空头）的桶；历史不足一天的不算。"""
    out: list[tuple[int, PositionSide]] = []
    for i in range(bisect_left(path.opens, since_ms), bisect_left(path.opens, until_ms)):
        open_ms = path.opens[i]
        first = bisect_left(path.opens, open_ms - _DAY_MS)
        if first == i or path.opens[0] > open_ms - _DAY_MS:
            continue
        if path.lows[i] < min(path.lows[first:i]):
            out.append((open_ms, "long"))
        if path.highs[i] > max(path.highs[first:i]):
            out.append((open_ms, "short"))
    return out


def day_ranges_pct(path: PricePath, days: frozenset[int]) -> list[float]:
    """给定 UTC 日（日序号）里每天的振幅 `(高 − 低) ÷ 低 × 100`。"""
    highs: dict[int, float] = {}
    lows: dict[int, float] = {}
    for open_ms, high, low in zip(path.opens, path.highs, path.lows, strict=True):
        day = open_ms // _DAY_MS
        if day in days:
            highs[day] = max(highs.get(day, high), high)
            lows[day] = min(lows.get(day, low), low)
    return [(highs[day] - lows[day]) / lows[day] * _PCT for day in sorted(highs)]


def band_lift(
    snapshots: Sequence[Snapshot],
    discounts: Mapping[CexVenue, float],
    path: PricePath,
    actual: Actuals,
    rules: LiqEstRules,
    draw: Draw,
) -> float | None:
    """带的命中率 ÷ 同距离随机价位的命中率。

    每个快照取每侧前几条带的峰值价位；`hit_window_h` 小时内被触及的，看触及前后的实际强平额是否达到
    前 `hit_baseline_days` 天均值的 `hit_ratio` 倍。对照组：同一时刻、同一侧，距离乘以 `draw()`
    给的随机倍数。对照组一次都没命中时按命中 1 次算，得到的是提升的下限。

    Returns:
        带或对照组没有任何可评价的触及时为 None。
    """
    cal = rules.calibration
    judge = _HitJudge(actual, rules)
    band_hits: list[bool] = []
    control_hits: list[bool] = []
    for snapshot in snapshots:
        raw: dict[PositionSide, dict[int, float]] = {side: {} for side in SIDES}
        for (venue, side), cells in snapshot.raw.items():
            for index, usd in cells.items():
                scaled = usd * discounts.get(venue, 0.0)
                raw[side][index] = raw[side].get(index, 0.0) + scaled
        horizon = _Horizon.of(path, snapshot.at_ms, cal.hit_window_h * _HOUR_MS)
        for band in top_bands(build_chart(raw, snapshot.price, rules), rules):
            level = (band.peak + 0.5) * rules.bands.model_bin_usd
            gap = level - snapshot.price
            band_hits += judge.at(horizon.first_touch(level, band.side), band.side)
            for _ in range(cal.random_draws):
                control = snapshot.price + gap * draw()
                control_hits += judge.at(horizon.first_touch(control, band.side), band.side)
    if not band_hits or not control_hits:
        return None
    control_rate = max(1, sum(control_hits)) / len(control_hits)
    return (sum(band_hits) / len(band_hits)) / control_rate


@dataclass(frozen=True, slots=True)
class _Horizon:
    """一个快照之后的一段价格：累计最低与累计最高，找首次触及只要二分。"""

    opens: tuple[int, ...]
    falling: tuple[float, ...]
    rising: tuple[float, ...]

    @classmethod
    def of(cls, path: PricePath, since_ms: int, span_ms: int) -> _Horizon:
        first, last = bisect_left(path.opens, since_ms), bisect_left(path.opens, since_ms + span_ms)
        return cls(
            path.opens[first:last],
            tuple(accumulate(path.lows[first:last], min)),
            tuple(accumulate(path.highs[first:last], max)),
        )

    def first_touch(self, level: float, side: PositionSide) -> int | None:
        """首次触及 `level` 的桶的开盘时刻；没有触及为 None。"""
        if side == "long":
            at = bisect_left(self.falling, -level, key=lambda low: -low)
        else:
            at = bisect_left(self.rising, level)
        return self.opens[at] if at < len(self.opens) else None


class _HitJudge:
    """触及前后的实际强平额是否显著高于平时。"""

    def __init__(self, actual: Actuals, rules: LiqEstRules) -> None:
        opens = sorted(set().union(*actual.observed.values())) if actual.observed else []
        self._opens = opens
        self._sums = {
            side: [0.0, *accumulate(actual.total(side, open_ms) for open_ms in opens)]
            for side in SIDES
        }
        self._ratio = rules.calibration.hit_ratio
        self._around_ms = rules.swept.actual_window_min * _MINUTE_MS
        self._baseline_ms = rules.calibration.hit_baseline_days * _DAY_MS

    def at(self, touch_ms: int | None, side: PositionSide) -> list[bool]:
        """一次触及的判定，包成 0 或 1 个元素：没有触及、或没有强平数据可比时不计入样本。"""
        if touch_ms is None:
            return []
        begin = touch_ms - self._around_ms
        around = self._mean(side, begin, touch_ms + STEP_MS + self._around_ms)
        usual = self._mean(side, begin - self._baseline_ms, begin)
        if around is None or usual is None:
            return []
        return [around > 0 and around >= self._ratio * usual]

    def _mean(self, side: PositionSide, since_ms: int, until_ms: int) -> float | None:
        """`[since_ms, until_ms)` 内有数据的桶的平均强平额。"""
        first, last = bisect_left(self._opens, since_ms), bisect_left(self._opens, until_ms)
        if last <= first:
            return None
        return (self._sums[side][last] - self._sums[side][first]) / (last - first)
