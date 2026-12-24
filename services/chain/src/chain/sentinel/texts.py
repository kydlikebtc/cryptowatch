"""链上哨兵文案的公共件：标签，以及数量、金额、价位、时刻的写法（纯函数）。

文案约定（各规则都遵守）：
- 中文、自写；只描述读数，不给操作指令。标题一行，要点行每行一句。
- 实测与估算分开：每条事件的明细里都有「口径」。画像标签一律注明「实验规则」；CEX 批次写「估算」与
  「不少于」；清算估算带标题带「模型」，未校准时不出现任何模型金额。
- 地址只用块里给的截断形式；缺的读数写「—」或「暂缺」，不写 0。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Final

from contract import CexVenue, Dir3, LiqProfileId, PositionSide
from sentinelkit.texts import fmt_usd, fmt_usd_m

__all__ = [
    "MEASURED",
    "MISSING",
    "PROFILE_LABELS",
    "SIDE_LABELS",
    "VENUE_LABELS",
    "fmt_m",
    "fmt_pnl",
    "fmt_price",
    "fmt_share",
    "fmt_size",
    "fmt_span",
    "fmt_utc",
    "fmt_utc_span",
    "price_key",
    "side_dir",
    "venue_lead",
]

MISSING: Final = "—"
MEASURED: Final = "实测，只覆盖被追踪的地址"
VENUE_LABELS: Final[Mapping[CexVenue, str]] = MappingProxyType(
    {"binance": "币安", "bybit": "Bybit", "okx": "OKX"}
)
SIDE_LABELS: Final[Mapping[PositionSide, str]] = MappingProxyType({"long": "多头", "short": "空头"})
PROFILE_LABELS: Final[Mapping[LiqProfileId, str]] = MappingProxyType(
    {"short": "短线带", "major": "大级别带"}
)

_MILLION: Final = 1_000_000.0
_THOUSAND: Final = 1_000.0
_ROUNDS_TO_MILLION: Final = 999_500.0
"""四舍五入到千会变成「1,000K」的金额，改用百万写。"""
_WHOLE_FROM: Final = 100.0


def side_dir(side: PositionSide) -> Dir3:
    """持仓方向 → 事件方向：多 1、空 -1。"""
    return 1 if side == "long" else -1


def venue_lead(venue: CexVenue) -> str:
    """放在中文前面的场所名：西文名后留一个空格。例：「币安」「OKX 」。"""
    name = VENUE_LABELS[venue]
    return f"{name} " if name.isascii() else name


def fmt_m(millions: float | None) -> str:
    """契约里的百万美元。例：$18.4M；缺为「—」。"""
    return MISSING if millions is None else fmt_usd_m(millions * _MILLION)


def fmt_pnl(usd: float) -> str:
    """盈亏，带正负号，按大小用 M / K / 整数。例：+$2.2M、-$640K、+$120。"""
    sign, size = "-" if usd < 0 else "+", abs(usd)
    if size >= _ROUNDS_TO_MILLION:
        return f"{sign}{fmt_usd_m(size)}"
    if size >= _THOUSAND:
        return f"{sign}${size / _THOUSAND:.0f}K"
    return f"{sign}${size:.0f}"


def fmt_price(price: float | None) -> str:
    """价格；缺为「—」。例：97,100。"""
    return MISSING if price is None else fmt_usd(price)


def fmt_span(low: float, high: float) -> str:
    """价格区间。例：96,900 – 97,400。"""
    return f"{fmt_usd(low)} – {fmt_usd(high)}"


def fmt_size(value: float, symbol: str) -> str:
    """标的币数量，不带正负号：≥ 100 不带小数，否则 2 位。例：1,234 BTC、51.50 BTC。"""
    return f"{value:,.{0 if abs(value) >= _WHOLE_FROM else 2}f} {symbol}"


def fmt_share(pct: float | None, digits: int = 0) -> str:
    """占比类百分数，不带正号；缺为「—」。例：62%。"""
    return MISSING if pct is None else f"{pct:.{digits}f}%"


def fmt_utc(ts_ms: int) -> str:
    """时刻。例：12-23 08:02 UTC。"""
    return datetime.fromtimestamp(ts_ms / _THOUSAND, tz=UTC).strftime("%m-%d %H:%M UTC")


def fmt_utc_span(start_ms: int, end_ms: int) -> str:
    """不跨天的时间段。例：12-23 07:45 – 08:00 UTC。"""
    begin = fmt_utc(start_ms).removesuffix(" UTC")
    return f"{begin} – {fmt_utc(end_ms).split(' ', 1)[1]}"


def price_key(price: float) -> str:
    """去重键里的价位：不带千分位、不丢精度、不用科学计数法。例：97250、0.5125。"""
    return f"{price:.8f}".rstrip("0").rstrip(".")
