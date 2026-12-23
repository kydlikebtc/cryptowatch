"""每个交割日的汇总：Max Pain、期权墙、平值 IV、预期波动（规格 3.4）。"""

from __future__ import annotations

import math
from statistics import median
from typing import Final

from contract import ExpiryRow
from market.calc._options_legs import ExpiryLegs, Leg

__all__ = ["expiry_row", "max_pain", "wall"]

_PCT: Final = 100.0
_PRICE_DP: Final = 2
_QTY_DP: Final = 4
_IV_DP: Final = 2


def _pain_at(settle: float, legs: tuple[Leg, ...]) -> float:
    """结算在 `settle` 时期权买方的总内在价值（币数量 × 美元）。"""
    return math.fsum(
        leg.oi_base * max(0.0, settle - leg.strike if leg.call else leg.strike - settle)
        for leg in legs
    )


def max_pain(legs: tuple[Leg, ...], spot: float) -> float | None:
    """使买方总内在价值最小的行权价（并列取离 `spot` 近的，再并列取低的）；没有 OI 为 None。"""
    live = tuple(leg for leg in legs if leg.oi_base > 0)
    if not live:
        return None
    strikes = sorted({leg.strike for leg in legs})
    return min(strikes, key=lambda k: (_pain_at(k, live), abs(k - spot), k))


def wall(legs: tuple[Leg, ...], spot: float, *, call: bool) -> float | None:
    """看涨 / 看跌 OI 最大的行权价（并列取离 `spot` 近的，再并列取低的）；该侧没有 OI 为 None。"""
    by_strike: dict[float, float] = {}
    for leg in legs:
        if leg.call == call and leg.oi_base > 0:
            by_strike[leg.strike] = by_strike.get(leg.strike, 0.0) + leg.oi_base
    if not by_strike:
        return None
    return min(by_strike, key=lambda k: (-by_strike[k], abs(k - spot), k))


def _atm_iv_pct(legs: tuple[Leg, ...]) -> float | None:
    """行权价最接近远期价 F 的看涨与看跌 `mark_iv` 的均值（只有一侧有效就取那一侧）。"""
    priced = [leg for leg in legs if leg.iv_pct is not None]
    if not priced:
        return None
    forward = median(leg.forward for leg in priced)
    atm_strike = min({leg.strike for leg in priced}, key=lambda k: (abs(k - forward), k))
    ivs = [leg.iv_pct for leg in priced if leg.strike == atm_strike and leg.iv_pct is not None]
    return math.fsum(ivs) / len(ivs)


def _rounded_price(value: float | None) -> float | None:
    if value is None or value <= 0:
        return None
    return round(value, _PRICE_DP)


def expiry_row(group: ExpiryLegs, spot: float, total_oi: float) -> ExpiryRow:
    """一个交割日的汇总行。预期波动 = S × atm_iv/100 × sqrt(T)，上下沿为 S ± 它（≤ 0 为 null）。"""
    atm_iv = _atm_iv_pct(group.legs)
    move = None if atm_iv is None else spot * atm_iv / _PCT * math.sqrt(group.t_years)
    oi = group.oi_base
    return ExpiryRow(
        expiry=group.expiry,
        rem_h=round(group.rem_h, _PRICE_DP),
        oi_btc=round(oi, _QTY_DP),
        oi_share=round(oi / total_oi, _QTY_DP) if total_oi > 0 else 0.0,
        max_pain=max_pain(group.legs, spot),
        call_wall=wall(group.legs, spot, call=True),
        put_wall=wall(group.legs, spot, call=False),
        expected_move_up=None if move is None else _rounded_price(spot + move),
        expected_move_dn=None if move is None else _rounded_price(spot - move),
        atm_iv=None if atm_iv is None else round(atm_iv, _IV_DP),
    )
