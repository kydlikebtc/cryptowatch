"""校准的样本够不够：拟合之前就能算出来的天数与大波动日（规格 7.4 / P6 规格 4.3）。

自动校准先用它把关：不够就不跑拟合，只报进度。`calibrate` 用的是同一份读数，两处口径不会分叉。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final

from chain.calc.liq_est._engine import STEP_MS
from chain.calc.liq_est._metrics import PricePath, day_ranges_pct
from chain.calc.liq_est._sample import Actuals, collect_actuals
from chain.calc.liq_est.types import CalibrationInputs, CalibrationSample
from chain.rules import LiqEstRules
from contract.liq_est import CALIBRATION_GAPS, CalibrationGap

__all__ = [
    "Material",
    "Reasons",
    "gaps_of",
    "gather",
    "measure_sample",
    "sample_reasons",
    "volatile_days",
    "whole_days",
]

_DAY_MS: Final = 86_400_000
_DAYS_DP: Final = 100
"""天数保留两位、向下取：29.996 天不能写成 30 天，看起来够了却没通过。"""

Reasons = tuple[tuple[CalibrationGap, str], ...]
"""没通过的原因：(契约里的归类, 给人看的一句话)。"""


@dataclass(frozen=True, slots=True)
class Material:
    """校准用的样本。

    Attributes:
        seen: 拟合场所既有强平数据（没有断流）、又有行情的 5 分钟桶。
    """

    actual: Actuals
    path: PricePath
    seen: frozenset[int]


def gather(inputs: CalibrationInputs, rules: LiqEstRules) -> Material:
    """归集实际强平与拟合场所的价格路径。"""
    venue = rules.calibration.fit_venue
    actual = collect_actuals(inputs.liq_minutes, inputs.liq_orders)
    path = PricePath.of(inputs.buckets, venue)
    return Material(actual, path, actual.observed.get(venue, frozenset()) & frozenset(path.opens))


def whole_days(material: Material) -> int:
    """满几天；门槛按它判。按实际观测到的时间折算，不是首末两点的跨度。"""
    return len(material.seen) * STEP_MS // _DAY_MS


def volatile_days(material: Material, rules: LiqEstRules) -> int:
    """有数据的 UTC 日里，振幅超过门槛的天数。"""
    ranges = day_ranges_pct(material.path, frozenset(at // _DAY_MS for at in material.seen))
    return sum(1 for value in ranges if value > rules.calibration.volatile_day_pct)


def sample_reasons(material: Material, rules: LiqEstRules) -> Reasons:
    """天数、大波动日不够，或一点数据都没有。"""
    cal = rules.calibration
    days, volatile = whole_days(material), volatile_days(material, rules)
    out: list[tuple[CalibrationGap, str]] = []
    if days < cal.min_days:
        out.append(("days", f"实际强平数据只有 {days} 天，不足 {cal.min_days} 天"))
    if volatile < cal.min_volatile_days:
        text = (
            f"振幅超过 {cal.volatile_day_pct:g}% 的交易日只有 {volatile} 天，"
            f"不足 {cal.min_volatile_days} 天"
        )
        out.append(("volatile_days", text))
    if not material.seen:
        out.append(("no_data", "拟合场所没有实际强平数据"))
    return tuple(out)


def gaps_of(reasons: Reasons) -> tuple[CalibrationGap, ...]:
    """原因的归类，按契约的固定顺序、不重复。"""
    found = {gap for gap, _ in reasons}
    return tuple(gap for gap in CALIBRATION_GAPS if gap in found)


def measure_sample(inputs: CalibrationInputs, rules: LiqEstRules) -> CalibrationSample:
    """只看样本够不够，不做拟合；`inputs.buckets` 有拟合场所的就行。"""
    material = gather(inputs, rules)
    reasons = sample_reasons(material, rules)
    days = len(material.seen) * STEP_MS / _DAY_MS
    return CalibrationSample(
        days=math.floor(days * _DAYS_DP) / _DAYS_DP,
        volatile_days=volatile_days(material, rules),
        gaps=gaps_of(reasons),
        reasons=tuple(text for _, text in reasons),
    )
