"""哨兵文案的格式化小工具：数字写法与方向词（各服务的规则文案共用，纯函数）。

数字写法统一走本模块：价格 `fmt_usd`（千分位，≥ 1000 不带小数）、百分数 `fmt_pct`（带正负号）、
倍数 `fmt_mult`、金额 `fmt_usd_m`（百万美元，$18.4M）、小时 `fmt_hours`；方向用 `dir_word`。
"""

from __future__ import annotations

from typing import Final

__all__ = ["dir_word", "fmt_hours", "fmt_mult", "fmt_pct", "fmt_usd", "fmt_usd_m"]

_WHOLE_FROM: Final = 1000.0
_MILLION: Final = 1_000_000.0


def fmt_usd(value: float) -> str:
    """价格：千分位；绝对值 ≥ 1000 不带小数，否则保留 2 位。例：97,275、0.52。"""
    return f"{value:,.0f}" if abs(value) >= _WHOLE_FROM else f"{value:,.2f}"


def fmt_pct(value: float, digits: int = 2) -> str:
    """百分数，带正负号。例：+1.84%、-0.92%。"""
    return f"{value:+.{digits}f}%"


def fmt_mult(value: float, digits: int = 2) -> str:
    """倍数。例：1.82 倍。"""
    return f"{value:.{digits}f} 倍"


def fmt_usd_m(usd: float, digits: int = 1) -> str:
    """美元金额折成百万美元。例：$18.4M。"""
    return f"${usd / _MILLION:,.{digits}f}M"


def fmt_hours(hours: float) -> str:
    """小时数：整数不带小数。例：6 小时、1.5 小时。"""
    return f"{hours:.0f} 小时" if float(hours).is_integer() else f"{hours:.1f} 小时"


def dir_word(direction: int) -> str:
    """方向词：1 → 向上，-1 → 向下，其余 → 空串。"""
    if direction > 0:
        return "向上"
    return "向下" if direction < 0 else ""
