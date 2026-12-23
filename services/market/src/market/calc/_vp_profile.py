"""成交量分布的直方图、POC 与价值区（纯函数，规格 3.3）。

价格档 = `floor(价格 ÷ 档宽)`；每根条的成交量在它 `[low, high]` 覆盖到的档之间**等额**摊分。
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Final

from market.domain import Bar1m

__all__ = ["build_histogram", "poc_bin", "value_area"]

_PCT: Final = 100.0
# 累计成交量与目标比较时的相对容差：抵消浮点求和误差，避免多并一档。
_REL_EPS: Final = 1e-12


def _is_usable(bar: Bar1m) -> bool:
    return bar.vol_base > 0 and 0 < bar.low <= bar.high and math.isfinite(bar.high)


def build_histogram(bars: Iterable[Bar1m], bin_usd: float) -> dict[int, float]:
    """档序号 → 成交量。成交量 ≤ 0 或高低价不合法的条忽略；总量守恒。"""
    hist: dict[int, float] = {}
    for bar in bars:
        if not _is_usable(bar):
            continue
        lo = math.floor(bar.low / bin_usd)
        hi = math.floor(bar.high / bin_usd)
        if lo == hi:
            hist[lo] = hist.get(lo, 0.0) + bar.vol_base
            continue
        share = bar.vol_base / (hi - lo + 1)
        for index in range(lo, hi + 1):
            hist[index] = hist.get(index, 0.0) + share
    return hist


def poc_bin(hist: Mapping[int, float]) -> int:
    """成交量最大的档；并列取最接近分布中心（最低档与最高档的中点）的，再并列取低的。

    Raises:
        ValueError: 直方图为空。
    """
    if not hist:
        raise ValueError("直方图为空，没有 POC")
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
    lo = hi = poc
    acc = hist.get(poc, 0.0)
    while acc < target - slack and (lo > lowest or hi < highest):
        below = hist.get(lo - 1, 0.0) if lo > lowest else None
        above = hist.get(hi + 1, 0.0) if hi < highest else None
        if above is None or (below is not None and below >= above):
            lo -= 1
            acc += below or 0.0
        else:
            hi += 1
            acc += above
    return lo, hi
