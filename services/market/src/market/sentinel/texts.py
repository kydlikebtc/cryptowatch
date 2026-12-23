"""哨兵文案的约定与格式化小工具（P2 规格 4.1）。

约定（规则与上下文行都遵守）：
- 全部中文、自己写，结构化：`title` 一行说清「什么周期 / 什么对象发生了什么」，不带数字堆砌；
  `lines` 每行一句、给出关键数字；`kv` 放完整明细。任何文本都不含换行，不用预排版的大段文字。
- 数字写法统一走本模块：价格 `fmt_usd`（千分位，≥ 1000 不带小数）、百分数 `fmt_pct`（带正负号）、
  倍数 `fmt_mult`、金额 `fmt_usd_m`（百万美元，$18.4M）、小时 `fmt_hours`。
- 周期写 `TF_LABELS`（"4H"、"1H"…）；方向用 `dir_word`（向上 / 向下）。
- 自定基线的判断用克制的措辞（「先按假信号对待」「留意」），不写确定性的涨跌断言。
- 只描述现象与口径，引导用「观察」「关注」「留意」；不写任何买卖、开平仓的指令式措辞。
- 文案里不出现任何令牌、地址、内部键名。
- 枚举值的中文名统一取本模块的 `*_LABELS` 表（级别、方向、判定、场所……），规则里不各写一份。
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from contract import BasisAlert, DevState, PivotKind, PivotLevelName, VolTag
from market.domain import Venue
from market.domain_p2 import (
    DivergenceKind,
    DivergenceVerdict,
    Timeframe,
    TrapSide,
    TrapStatus,
    TrapStrength,
)

__all__ = [
    "ACCUMULATING",
    "BASIS_ALERT_LABELS",
    "DEV_STATE_PHRASES",
    "DIVERGENCE_LABELS",
    "PIVOT_KIND_LABELS",
    "PIVOT_LEVEL_LABELS",
    "TF_LABELS",
    "TRAP_SIDE_LABELS",
    "TRAP_STATUS_LABELS",
    "TRAP_STRENGTH_LABELS",
    "VENUE_LABELS",
    "VERDICT_LABELS",
    "VOL_TAG_LABELS",
    "dir_word",
    "fmt_hours",
    "fmt_mult",
    "fmt_pct",
    "fmt_usd",
    "fmt_usd_m",
]

TF_LABELS: Final[Mapping[Timeframe, str]] = MappingProxyType(
    {"15m": "15 分钟", "1h": "1H", "4h": "4H", "1d": "日线", "1w": "周线"}
)
VOL_TAG_LABELS: Final[Mapping[VolTag, str]] = MappingProxyType(
    {"thin": "缩量", "warm": "温和放量", "hot": "明显放量"}
)
ACCUMULATING: Final = "积累中"
"""基线不足时代替数字的写法。"""
DEV_STATE_PHRASES: Final[Mapping[DevState, str]] = MappingProxyType(
    {
        "above_vah": "现价在价值区上方",
        "inside": "现价在价值区内",
        "below_val": "现价在价值区下方",
        "outside_high": "现价探出上沿，尚未收盘确认",
        "outside_low": "现价探出下沿，尚未收盘确认",
    }
)
"""现价相对 4H 箱体与箱内价值区的位置（上下文行用）。"""
PIVOT_LEVEL_LABELS: Final[Mapping[PivotLevelName, str]] = MappingProxyType(
    {"small": "小级别", "mid": "中级别", "large": "大级别"}
)
PIVOT_KIND_LABELS: Final[Mapping[PivotKind, str]] = MappingProxyType(
    {"high": "高点", "low": "低点"}
)
TRAP_SIDE_LABELS: Final[Mapping[TrapSide, str]] = MappingProxyType(
    {"long": "多单", "short": "空单"}
)
TRAP_STATUS_LABELS: Final[Mapping[TrapStatus, str]] = MappingProxyType(
    {
        "open": "成本区内",
        "tentative": "疑似被套",
        "trapped": "被套",
        "in_profit": "浮盈",
        "archived": "已归档",
    }
)
TRAP_STRENGTH_LABELS: Final[Mapping[TrapStrength, str]] = MappingProxyType(
    {"strong": "强", "mid": "中", "weak": "弱"}
)
DIVERGENCE_LABELS: Final[Mapping[DivergenceKind, str]] = MappingProxyType(
    {"bearish": "看跌背离", "bullish": "看涨背离"}
)
VERDICT_LABELS: Final[Mapping[DivergenceVerdict, str]] = MappingProxyType(
    {"tentative": "待确认（缩量）", "pending": "待确认", "confirmed": "已确认", "expired": "已失效"}
)
VENUE_LABELS: Final[Mapping[Venue, str]] = MappingProxyType(
    {
        "binance": "币安",
        "binance_coinm": "币安币本位",
        "bybit": "Bybit",
        "okx": "OKX",
        "coinbase": "Coinbase",
        "hyperliquid": "Hyperliquid",
        "deribit": "Deribit",
    }
)
BASIS_ALERT_LABELS: Final[Mapping[BasisAlert, str]] = MappingProxyType(
    {"none": "正常", "regular": "常规档", "super": "极端档"}
)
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
