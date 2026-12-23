"""做市商 Gamma 敞口：按行权价的分布与 gamma_flip 网格求根（规格 3.4）。

口径（自定基线，见规则 `options.dealer_assumption`）：做市商净多看涨、净空看跌，
GEX = Γ × OI（币）× S² × (`gex_move_pct` ÷ 100) ×（看涨 +1 / 看跌 −1），单位美元。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Final

from contract import GexPoint
from market.calc import _black76
from market.calc._options_legs import ExpiryLegs

__all__ = ["gamma_flip", "gex_profile", "net_gex_usd"]

_PCT: Final = 100.0
_MILLION: Final = 1_000_000.0
_GEX_DP: Final = 4
_PRICE_DP: Final = 2


def _group_gex(group: ExpiryLegs, spot: float, base_spot: float) -> dict[float, float]:
    """一个交割日在标的价 `spot` 下各行权价的带符号 Γ × OI × S²（未乘波动幅度）。

    `spot` 偏离快照时的 `base_spot` 时，各合约的远期价按同样比例平移（保持基差比例不变）。
    """
    scale = spot / base_spot
    out: dict[float, float] = {}
    for leg in group.legs:
        if leg.iv is None:
            continue
        gamma = _black76.gamma(leg.forward * scale, leg.strike, group.t_years, leg.iv)
        signed = gamma * leg.oi_base * spot * spot * (1.0 if leg.call else -1.0)
        out[leg.strike] = out.get(leg.strike, 0.0) + signed
    return out


def gex_profile(
    groups: Sequence[ExpiryLegs], spot: float, move_pct: float
) -> tuple[tuple[GexPoint, ...], float | None]:
    """（按行权价升序的 GEX 分布, 合计）——单位百万美元；没有任何可算希腊值的合约时合计为 None。"""
    totals: dict[float, float] = {}
    for group in groups:
        for strike, value in _group_gex(group, spot, spot).items():
            totals[strike] = totals.get(strike, 0.0) + value
    if not totals:
        return (), None
    unit = move_pct / _PCT / _MILLION
    points = tuple(
        GexPoint(strike=strike, gex_m=round(totals[strike] * unit, _GEX_DP))
        for strike in sorted(totals)
    )
    return points, round(math.fsum(totals.values()) * unit, _GEX_DP)


def net_gex_usd(
    groups: Sequence[ExpiryLegs], spot: float, base_spot: float, move_pct: float
) -> float:
    """标的价移到 `spot` 时的全链净 GEX，美元。"""
    raw = math.fsum(v for group in groups for v in _group_gex(group, spot, base_spot).values())
    return raw * move_pct / _PCT


def _grid(spot: float, range_pct: float, step_usd: float) -> list[float]:
    """`spot` ±`range_pct`% 内落在 `step_usd` 整数倍上的价位，升序。"""
    lo = max(spot * (1 - range_pct / _PCT), step_usd)
    hi = spot * (1 + range_pct / _PCT)
    first, last = math.ceil(lo / step_usd), math.floor(hi / step_usd)
    return [k * step_usd for k in range(first, last + 1)]


def gamma_flip(
    groups: Sequence[ExpiryLegs], spot: float, range_pct: float, step_usd: float, move_pct: float
) -> float | None:
    """净 GEX 的符号翻转价：相邻两个非零网格点异号处线性插值，取离 `spot` 最近的；没有为 None。"""
    crossings: list[float] = []
    prev: tuple[float, float] | None = None
    for x in _grid(spot, range_pct, step_usd):
        y = net_gex_usd(groups, x, spot, move_pct)
        if y == 0.0:
            continue
        if prev is not None and (prev[1] < 0) != (y < 0):
            x0, y0 = prev
            crossings.append(x0 + (x - x0) * (-y0) / (y - y0))
        prev = (x, y)
    if not crossings:
        return None
    return round(min(crossings, key=lambda c: (abs(c - spot), c)), _PRICE_DP)
