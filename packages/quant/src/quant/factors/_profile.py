"""成交量分布：直方图、POC、价值区。算法与页面的 structure 块逐步相同，只是条更粗（15m）。

价格档 = `floor(价格 ÷ 档宽)`；每根条的成交量在它 `[low, high]` 覆盖到的档之间等额摊分。
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Final

from quant.series import Bar

__all__ = ["build_profile", "poc_bin", "value_area"]

_PCT: Final = 100.0
_REL_EPS: Final = 1e-12
"""累计量与目标比较时的相对容差：抵消浮点求和误差，避免多并一档。"""


def build_profile(bars: Iterable[Bar], bin_usd: float) -> dict[int, float]:
    """档序号 → 成交量，BTC。没有成交量或高低价不合法的条忽略；总量守恒。"""
    hist: dict[int, float] = {}
    for bar in bars:
        if bar.vol_base <= 0 or not 0 < bar.low <= bar.high:
            continue
        low, high = math.floor(bar.low / bin_usd), math.floor(bar.high / bin_usd)
        share = bar.vol_base / (high - low + 1)
        for index in range(low, high + 1):
            hist[index] = hist.get(index, 0.0) + share
    return hist


def poc_bin(hist: Mapping[int, float]) -> int:
    """成交量最大的档；并列取最接近分布中心（最低档与最高档的中点）的，再并列取低的。

    `hist` 不能为空（由调用方保证）。
    """
    top = max(hist.values())
    centre = (min(hist) + max(hist)) / 2
    return min((k for k, v in hist.items() if v == top), key=lambda k: (abs(k - centre), k))


def value_area(hist: Mapping[int, float], poc: int, value_area_pct: float) -> tuple[int, int]:
    """从 POC 向两侧扩展到累计 ≥ `value_area_pct`%，返回（最低档, 最高档）。

    每次并入上下相邻两档中成交量较大的一档（并列取下方）；一侧到头就只向另一侧扩展。
    """
    lowest, highest = min(hist), max(hist)
    target = math.fsum(hist.values()) * value_area_pct / _PCT
    slack = abs(target) * _REL_EPS
    low = high = poc
    total = hist[poc]
    while total < target - slack and (low > lowest or high < highest):
        below = hist.get(low - 1, 0.0) if low > lowest else -1.0
        above = hist.get(high + 1, 0.0) if high < highest else -1.0
        if below >= above:
            low, total = low - 1, total + below
        else:
            high, total = high + 1, total + above
    return low, high
