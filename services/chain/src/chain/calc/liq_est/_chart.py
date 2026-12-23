"""价位强度曲线与成带（规格 7.3）：$50 桶滑动平均、分位门槛、局部峰值。"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Final

from chain.calc.mathx import percentile
from chain.rules import LiqEstRules
from contract import BandStrength, PositionSide

__all__ = ["Band", "Chart", "Curve", "build_chart", "clip_to_side", "top_bands"]

_PCT: Final = 100.0


@dataclass(frozen=True, slots=True)
class Curve:
    """一侧在 `[first, first + len)` 桶上的平滑值与两道门槛（该侧非空桶的分位）。"""

    first: int
    smooth: tuple[float, ...]
    high: float
    med: float

    def at(self, index: int) -> float:
        """某个桶的平滑值；图外为 0。"""
        offset = index - self.first
        return self.smooth[offset] if 0 <= offset < len(self.smooth) else 0.0

    def strength(self, value: float) -> BandStrength | None:
        """一个平滑值达到的强度。"""
        if value <= 0 or value < self.med:
            return None
        return "high" if value >= self.high else "med"


@dataclass(frozen=True, slots=True)
class Chart:
    """一档的强度图；`peak` 是两侧平滑值的最大者，相对强度以它为 100。"""

    long: Curve
    short: Curve
    peak: float

    def curve(self, side: PositionSide) -> Curve:
        """某一侧的曲线。"""
        return self.long if side == "long" else self.short

    def rel(self, value: float) -> float:
        """相对强度 0–100。"""
        return min(_PCT, value / self.peak * _PCT) if self.peak > 0 else 0.0


@dataclass(frozen=True, slots=True)
class Band:
    """一条带：`[first, last]` 是桶序号（含两端），`peak` 是峰所在的桶，`value` 是峰的平滑值。"""

    side: PositionSide
    first: int
    last: int
    peak: int
    value: float
    strength: BandStrength


def build_chart(
    raw: Mapping[PositionSide, Mapping[int, float]], price: float, rules: LiqEstRules
) -> Chart:
    """由各价位桶的名义额算出现价 ± `range_pct` 内的强度图。

    Args:
        raw: 侧 → (桶序号 → 名义额)。
    """
    width, spread = rules.bands.model_bin_usd, rules.bands.range_pct / _PCT
    first = math.ceil(price * (1 - spread) / width)
    last = math.floor(price * (1 + spread) / width)
    long = _curve(raw["long"], first, last, rules)
    short = _curve(raw["short"], first, last, rules)
    peak = max(max(long.smooth, default=0.0), max(short.smooth, default=0.0))
    return Chart(long, short, peak)


def _curve(values: Mapping[int, float], first: int, last: int, rules: LiqEstRules) -> Curve:
    n = rules.bands.smooth_bins
    half = n // 2
    padded = [values.get(index, 0.0) for index in range(first - half, last + half + 1)]
    smooth = tuple(math.fsum(padded[i : i + n]) / n for i in range(max(0, last - first + 1)))
    filled = [value for value in smooth if value > 0]
    return Curve(
        first=first,
        smooth=smooth,
        high=percentile(filled, rules.bands.high_pct) or 0.0,
        med=percentile(filled, rules.bands.med_pct) or 0.0,
    )


def top_bands(chart: Chart, rules: LiqEstRules) -> tuple[Band, ...]:
    """每侧峰值最大的至多 `max_per_side` 条带，按价位降序。"""
    bands: list[Band] = []
    sides: tuple[PositionSide, ...] = ("long", "short")
    for side in sides:
        found = _peaks(chart.curve(side), side)
        found.sort(key=lambda band: (-band.value, band.first))
        bands.extend(found[: rules.bands.max_per_side])
    return tuple(sorted(bands, key=lambda band: (-band.first, band.side)))


def clip_to_side(band: Band, price_bin: int) -> Band:
    """平滑会把现价那一桶摊到隔壁：带的边界截在现价所在的桶，多头不越到现价上方，空头反之。"""
    if band.side == "long":
        return replace(band, last=max(band.first, min(band.last, price_bin)))
    return replace(band, first=min(band.last, max(band.first, price_bin)))


def _peaks(curve: Curve, side: PositionSide) -> list[Band]:
    """达到 med 的局部峰值；一段等高的平台算一个峰，取正中的桶。"""
    values = curve.smooth
    out: list[Band] = []
    start = 0
    while start < len(values):
        end = start
        while end + 1 < len(values) and values[end + 1] == values[start]:
            end += 1
        left = values[start - 1] if start > 0 else 0.0
        right = values[end + 1] if end + 1 < len(values) else 0.0
        strength = curve.strength(values[start])
        if strength is not None and values[start] > left and values[start] > right:
            lo, hi = _extent(curve, start, end)
            peak = curve.first + (start + end) // 2
            out.append(
                Band(side, curve.first + lo, curve.first + hi, peak, values[start], strength)
            )
        start = end + 1
    return out


def _extent(curve: Curve, start: int, end: int) -> tuple[int, int]:
    """从峰往两边扩到跌破 med 或转头向上为止；两峰之间的谷底归价位较低的那条，互不重叠。"""
    values = curve.smooth
    lo, hi = start, end
    while lo > 0 and curve.med <= values[lo - 1] < values[lo]:
        if lo - 2 >= 0 and values[lo - 2] > values[lo - 1]:
            break
        lo -= 1
    while hi + 1 < len(values) and curve.med <= values[hi + 1] < values[hi]:
        hi += 1
    return lo, hi
