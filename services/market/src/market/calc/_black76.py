"""Black-76 希腊值（贴现因子取 1）。波动率一律是**小数**（0.55 表示 55%）。"""

from __future__ import annotations

import math
from typing import Final

__all__ = ["delta", "gamma"]

_SQRT_2: Final = math.sqrt(2.0)
_INV_SQRT_2PI: Final = 1.0 / math.sqrt(2.0 * math.pi)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / _SQRT_2))


def _norm_pdf(x: float) -> float:
    return _INV_SQRT_2PI * math.exp(-0.5 * x * x)


def _is_degenerate(forward: float, strike: float, t_years: float, iv: float) -> bool:
    return t_years <= 0 or iv <= 0 or forward <= 0 or strike <= 0


def _d1(forward: float, strike: float, t_years: float, iv: float) -> float:
    vol_sqrt_t = iv * math.sqrt(t_years)
    return (math.log(forward / strike) + 0.5 * vol_sqrt_t * vol_sqrt_t) / vol_sqrt_t


def gamma(forward: float, strike: float, t_years: float, iv: float) -> float:
    """`φ(d1) ÷ (F × iv × sqrt(T))`；到期、零波动或非正价格时为 0.0。"""
    if _is_degenerate(forward, strike, t_years, iv):
        return 0.0
    return _norm_pdf(_d1(forward, strike, t_years, iv)) / (forward * iv * math.sqrt(t_years))


def delta(forward: float, strike: float, t_years: float, iv: float, *, call: bool) -> float:
    """看涨 `N(d1)`，看跌 `N(d1) − 1`；退化输入按内在价值给 0 / ±1。"""
    if _is_degenerate(forward, strike, t_years, iv):
        if call:
            return 1.0 if forward > strike else 0.0
        return -1.0 if forward < strike else 0.0
    cdf = _norm_cdf(_d1(forward, strike, t_years, iv))
    return cdf if call else cdf - 1.0
