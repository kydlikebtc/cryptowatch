"""规则共用的小工具（全部纯函数）：严重度升降、补充的数字写法、时长与方向的写法。

数字的基本写法在 `market.sentinel.texts`（签名已锁定）；这里只放它没有、而多条规则都要用的几种。
"""

from __future__ import annotations

from typing import Final

from contract import SEVERITIES, Dir3, Severity
from market.sentinel.texts import fmt_hours, fmt_usd

__all__ = [
    "DAY_MS",
    "HOUR_MS",
    "MINUTE_MS",
    "dir_label",
    "dir_slug",
    "fmt_age",
    "fmt_elapsed",
    "fmt_qty",
    "fmt_size",
    "fmt_span",
    "fmt_z",
    "raise_severity",
    "sign",
]

MINUTE_MS: Final = 60_000
HOUR_MS: Final = 3_600_000
DAY_MS: Final = 86_400_000
_QTY_WHOLE_FROM: Final = 100.0
_AGE_IN_DAYS_FROM_H: Final = 48.0


def raise_severity(severity: Severity, steps: int = 1) -> Severity:
    """严重度升（负数为降）`steps` 档，到头为止：info < warn < alert。"""
    position = SEVERITIES.index(severity) + steps
    return SEVERITIES[min(max(position, 0), len(SEVERITIES) - 1)]


def sign(value: float) -> Dir3:
    """数值的方向：正 1、负 -1、零 0。"""
    if value > 0:
        return 1
    return -1 if value < 0 else 0


def dir_slug(direction: int) -> str:
    """去重键里的方向写法：1 → up，其余 → down。"""
    return "up" if direction > 0 else "down"


def dir_label(direction: int) -> str:
    """明细里的方向写法：向上 / 向下 / 无。"""
    if direction > 0:
        return "向上"
    return "向下" if direction < 0 else "无"


def fmt_qty(value: float, symbol: str) -> str:
    """标的币数量，带正负号与币种：绝对值 ≥ 100 不带小数，否则 2 位。例：+1,850 BTC、-12.50 BTC。"""
    digits = 0 if abs(value) >= _QTY_WHOLE_FROM else 2
    return f"{value:+,.{digits}f} {symbol}"


def fmt_size(value: float, symbol: str) -> str:
    """标的币数量，不带正负号（存量、阈值用）。例：11,500 BTC、12.50 BTC。"""
    digits = 0 if abs(value) >= _QTY_WHOLE_FROM else 2
    return f"{value:,.{digits}f} {symbol}"


def fmt_z(value: float) -> str:
    """z 值，带正负号、两位小数。例：+2.71。"""
    return f"{value:+.2f}"


def fmt_span(low: float, high: float) -> str:
    """价格区间。例：96,000 – 98,000。"""
    return f"{fmt_usd(low)} – {fmt_usd(high)}"


def fmt_elapsed(hours: float) -> str:
    """已经过去的小时数，取 1 位小数；不足 0.1 小时不写成「0 小时」。例：6 小时、0.5 小时。"""
    rounded = round(hours, 1)
    return "不足 0.1 小时" if rounded <= 0 else fmt_hours(rounded)


def fmt_age(length_ms: int) -> str:
    """一段时长的写法：不足 48 小时写整小时，否则写天（1 位小数）。例：20 小时、8.3 天。"""
    hours = max(length_ms, 0) / HOUR_MS
    if hours < _AGE_IN_DAYS_FROM_H:
        return f"{hours:.0f} 小时"
    return f"{hours / 24:.1f} 天"
