"""25Δ 偏度 = IV(25Δ put) − IV(25Δ call)，在剩余时间上插值到目标天数（规格 3.4）。"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise
from typing import Final

from market.calc import _black76
from market.calc._options_legs import ExpiryLegs

__all__ = ["expiry_skew", "skew_at_target"]

_HOURS_PER_DAY: Final = 24.0
_SKEW_DP: Final = 2


def _iv_at_delta(group: ExpiryLegs, target: float, *, call: bool) -> float | None:
    """在相邻行权价之间按 Delta 线性插值出 Delta = `target` 处的 IV（百分数）；夹不住为 None。"""
    points = [
        (_black76.delta(leg.forward, leg.strike, group.t_years, leg.iv, call=call), leg.iv_pct)
        for leg in group.legs
        if leg.call == call and leg.iv is not None and leg.iv_pct is not None
    ]
    for (d0, iv0), (d1, iv1) in pairwise(points):
        if d0 == d1 or (d0 - target) * (d1 - target) > 0:
            continue
        return iv0 + (iv1 - iv0) * (target - d0) / (d1 - d0)
    return None


def expiry_skew(group: ExpiryLegs, skew_delta: float) -> float | None:
    """一个交割日的偏度（波动率百分点）；任一侧插不出来为 None，不外推。"""
    put_iv = _iv_at_delta(group, -skew_delta, call=False)
    call_iv = _iv_at_delta(group, skew_delta, call=True)
    if put_iv is None or call_iv is None:
        return None
    return put_iv - call_iv


def skew_at_target(
    groups: Sequence[ExpiryLegs], skew_delta: float, target_days: float
) -> float | None:
    """取剩余时间最接近 `target_days` 的前后两个交割日线性插值；只有一侧就取那一个。"""
    points = [
        (group.rem_h / _HOURS_PER_DAY, skew)
        for group in groups
        if (skew := expiry_skew(group, skew_delta)) is not None
    ]
    below = max((p for p in points if p[0] <= target_days), default=None, key=lambda p: p[0])
    above = min((p for p in points if p[0] >= target_days), default=None, key=lambda p: p[0])
    if below is None or above is None:
        only = below or above
        return None if only is None else round(only[1], _SKEW_DP)
    if above[0] == below[0]:
        return round(below[1], _SKEW_DP)
    weight = (target_days - below[0]) / (above[0] - below[0])
    return round(below[1] + weight * (above[1] - below[1]), _SKEW_DP)
