"""本目录共用的换算：名义额、百万美元、展示精度。求和一律用 `math.fsum`，与输入顺序无关。"""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Final

from chain.calc.mathx import round_sig
from chain.domain import HlPosition

__all__ = [
    "HOUR_MS",
    "SIZE_EPS",
    "notional",
    "pct_of",
    "positive",
    "show_price",
    "show_size",
    "total_size",
    "upnl",
    "usd_m",
]

HOUR_MS: Final = 3_600_000
SIZE_EPS: Final = 1e-9
"""数量的浮点残差：绝对值不超过它视为 0（接口的最小下单单位远大于它）。"""
_MILLION: Final = 1e6
_PCT: Final = 100.0
_USD_M_DIGITS: Final = 3
_SIZE_DIGITS: Final = 8
_PRICE_SIG: Final = 8


def notional(position: HlPosition, price: float) -> float:
    """按现价重算的名义额，美元（不用接口自带的）。"""
    return abs(position.size_base) * price


def upnl(position: HlPosition, price: float) -> float:
    """按现价重算的浮盈亏，美元，亏损为负。"""
    return position.size_base * (price - position.entry_price)


def total_size(positions: Iterable[HlPosition]) -> float:
    """数量绝对值之和。"""
    return math.fsum(abs(p.size_base) for p in positions)


def usd_m(usd: float) -> float:
    """美元 → 百万美元，保留 3 位小数。"""
    return round(usd / _MILLION, _USD_M_DIGITS)


def pct_of(part: float, whole: float, digits: int = 2) -> float | None:
    """`part ÷ whole × 100`；分母不为正时为 None。"""
    return None if whole <= 0 else round(part / whole * _PCT, digits)


def show_size(size: float) -> float:
    """对外的数量：去掉累加产生的浮点尾数。"""
    return round(size, _SIZE_DIGITS)


def show_price(price: float) -> float:
    """对外的均价：8 位有效数字，不同价位的标的都够用。"""
    return round_sig(price, _PRICE_SIG)


def positive(value: float | None) -> float | None:
    """契约里必须为正的可空字段：接口给 0 或负数时按「没有」处理。"""
    return value if value is not None and value > 0 else None
