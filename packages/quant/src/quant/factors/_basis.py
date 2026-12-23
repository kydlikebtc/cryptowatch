"""基差因子的内部工具：某时刻的基差、近 N 天基差的均值与标准差（口径同线上衍生品块）。"""

from __future__ import annotations

import math
from dataclasses import dataclass

from quant.asof import AsOf
from quant.factors._hour_grid import Probe
from quant.factors._two_ends import PCT, duration_ms, price_reading
from quant.factors.params import Params
from quant.factors.spec import RawResult, Reason
from quant.series import DAY_MS, HOUR_MS

__all__ = ["BasisStats", "basis_at", "basis_stats"]


@dataclass(frozen=True, slots=True)
class BasisStats:
    """历史基差的统计量，%；`std` 是总体标准差，必大于 0。"""

    mean: float
    std: float
    coverage: float


def basis_at(reader: AsOf, params: Params, at_ms: int) -> float | Reason:
    """`at_ms` 时刻的基差：`（标记价 ÷ 现货 − 1）× 100`，两边都取收盘在该时刻的 15m 条。"""
    venue = params.text("venue")
    perp = price_reading(reader, venue, params.text("perp_market"), at_ms)
    spot = price_reading(reader, venue, params.text("spot_market"), at_ms)
    if isinstance(perp, str):
        return perp
    return spot if isinstance(spot, str) else (perp.value / spot.value - 1) * PCT


def basis_stats(probe: Probe, reader: AsOf, params: Params) -> BasisStats | RawResult:
    """`(t − base_days, t]` 内全部历史点的均值与总体标准差。

    覆盖度按「有点的小时格 ÷ 应有小时格」算，与抽样密度（线上 5 分钟、长历史 15 分钟）无关。
    """
    window_ms = duration_ms(params, "base_days", DAY_MS)
    start_ms = probe.t_ms - window_ms
    metric = params.text("history_metric")
    points = [p for p in reader.points(metric, start_ms, probe.t_ms) if p.value is not None]
    if not points:
        return probe.missing("no_data", coverage=0.0, metric=metric)
    hours = {(p.avail_ms - start_ms - 1) // HOUR_MS for p in points}
    coverage = len(hours) * HOUR_MS / window_ms
    as_of_ms = points[-1].avail_ms
    if coverage < params.num("min_coverage"):
        return probe.missing("low_coverage", coverage=coverage, as_of_ms=as_of_ms, metric=metric,
                             points=len(points))  # fmt: skip
    values = [p.value for p in points if p.value is not None]
    mean = math.fsum(values) / len(values)
    std = math.sqrt(math.fsum((value - mean) ** 2 for value in values) / len(values))
    if std <= 0 or min(values) == max(values):
        return probe.missing("zero_dispersion", coverage=coverage, as_of_ms=as_of_ms, metric=metric)
    return BasisStats(mean, std, coverage)
