"""费率因子的内部工具：各所读数、按 OI 折成的权重、加权平均。"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping

from common.logging import get_logger
from quant.asof import AsOf
from quant.factors._two_ends import Reading, duration_ms, reading_at, worst_reason
from quant.factors.params import Params
from quant.factors.spec import Reason
from quant.rules import RulesError
from quant.series import HOUR_MS, MINUTE_MS

__all__ = ["oi_weights", "rates_at", "venue_names", "weighted_rate"]

_log = get_logger(__name__)


def venue_names(params: Params) -> tuple[str, ...]:
    """参与加权的场所名单。

    Raises:
        RulesError: 名单为空。
    """
    venues = params.texts("venues")
    if not venues:
        raise RulesError("因子参数 'venues' 不能为空")
    return venues


def rates_at(reader: AsOf, params: Params, at_ms: int) -> tuple[dict[str, Reading], Reason]:
    """某时刻各所的 8 小时等效费率，%。

    Returns:
        （在场场所 → 读数, 一家都不在场时该用的原因）。
    """
    max_age_ms = duration_ms(params, "max_age_h", HOUR_MS)
    found = {
        venue: reading_at(reader, f"funding_8h_pct:{venue}", at_ms, max_age_ms)
        for venue in venue_names(params)
    }
    present = {venue: item for venue, item in found.items() if not isinstance(item, str)}
    return present, worst_reason(item for item in found.values() if isinstance(item, str))


def _side_factor(params: Params, venue: str) -> float:
    factors = params.table("oi_side_factor")
    if venue not in factors:
        raise RulesError(f"因子参数 'oi_side_factor' 缺少场所 {venue!r}，现有: {sorted(factors)}")
    return factors[venue]


def oi_weights(
    reader: AsOf, params: Params, venues: Iterable[str], at_ms: int
) -> dict[str, Reading] | None:
    """某时刻各所的权重（OI × 折算系数）；任何一所没有正的 OI 就整体为 None，由调用方改等权。"""
    tolerance_ms = duration_ms(params, "tol_min", MINUTE_MS)
    weights: dict[str, Reading] = {}
    for venue in venues:
        factor = _side_factor(params, venue)
        oi = reading_at(reader, f"oi_base:{venue}", at_ms, tolerance_ms)
        if isinstance(oi, str) or oi.value * factor <= 0:
            _log.debug("funding_equal_weighted", ts_ms=at_ms, venue=venue,
                       reason=oi if isinstance(oi, str) else "non_positive_oi")  # fmt: skip
            return None
        weights[venue] = Reading(oi.value * factor, oi.avail_ms)
    return weights


def weighted_rate(rates: Mapping[str, Reading], weights: Mapping[str, Reading] | None) -> float:
    """按权重平均；`weights` 为 None 时等权。`weights` 的场所须与 `rates` 相同。"""
    if weights is None:
        return math.fsum(rate.value for rate in rates.values()) / len(rates)
    total = math.fsum(weight.value for weight in weights.values())
    return math.fsum(rate.value * weights[venue].value for venue, rate in rates.items()) / total
