"""样例哨兵事件用的数字与时刻写法，与两个服务真正下发的文案逐字一致。

契约包不能依赖服务，这里只能另写一份；是否走样由两个服务的对拍测试看着
（`services/*/tests/sentinel/test_contract_samples.py`）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Final

__all__ = [
    "fmt_hours",
    "fmt_m",
    "fmt_mult",
    "fmt_pct",
    "fmt_pnl",
    "fmt_qty",
    "fmt_share",
    "fmt_size",
    "fmt_span",
    "fmt_usd",
    "fmt_usd_m",
    "fmt_utc",
    "fmt_utc_span",
]

_THOUSAND: Final = 1_000.0
_MILLION: Final = 1_000_000.0
_ROUNDS_TO_MILLION: Final = 999_500.0
_WHOLE_SIZE_FROM: Final = 100.0


def fmt_usd(value: float) -> str:
    """价格：绝对值 ≥ 1000 不带小数，否则 2 位。例：97,275、0.52。"""
    return f"{value:,.0f}" if abs(value) >= _THOUSAND else f"{value:,.2f}"


def fmt_pct(value: float, digits: int = 2) -> str:
    """百分数，带正负号。例：+1.84%。"""
    return f"{value:+.{digits}f}%"


def fmt_mult(value: float, digits: int = 2) -> str:
    """倍数。例：1.82 倍。"""
    return f"{value:.{digits}f} 倍"


def fmt_usd_m(usd: float, digits: int = 1) -> str:
    """美元金额折成百万美元。例：$18.4M。"""
    return f"${usd / _MILLION:,.{digits}f}M"


def fmt_m(millions: float) -> str:
    """契约里的百万美元。例：$18.4M。"""
    return fmt_usd_m(millions * _MILLION)


def fmt_pnl(usd: float) -> str:
    """盈亏，带正负号。例：+$2.2M、-$640K、+$120。"""
    sign, size = "-" if usd < 0 else "+", abs(usd)
    if size >= _ROUNDS_TO_MILLION:
        return f"{sign}{fmt_usd_m(size)}"
    if size >= _THOUSAND:
        return f"{sign}${size / _THOUSAND:.0f}K"
    return f"{sign}${size:.0f}"


def fmt_size(value: float, symbol: str) -> str:
    """标的币数量，不带正负号：≥ 100 不带小数，否则 2 位。例：1,234 BTC、51.50 BTC。"""
    return f"{value:,.{0 if abs(value) >= _WHOLE_SIZE_FROM else 2}f} {symbol}"


def fmt_qty(value: float, symbol: str) -> str:
    """标的币数量，带正负号，小数位同 `fmt_size`。例：+1,850 BTC、-12.50 BTC。"""
    return f"{value:+,.{0 if abs(value) >= _WHOLE_SIZE_FROM else 2}f} {symbol}"


def fmt_hours(hours: float) -> str:
    """小时数：整数不带小数。例：6 小时、1.5 小时。"""
    return f"{hours:.0f} 小时" if float(hours).is_integer() else f"{hours:.1f} 小时"


def fmt_span(low: float, high: float) -> str:
    """价格区间。例：96,900 – 97,400。"""
    return f"{fmt_usd(low)} – {fmt_usd(high)}"


def fmt_share(pct: float | None, digits: int = 0) -> str:
    """占比类百分数，不带正号；缺为「—」。例：62%。"""
    return "—" if pct is None else f"{pct:.{digits}f}%"


def fmt_utc(ts_ms: int) -> str:
    """时刻。例：12-23 08:02 UTC。"""
    return datetime.fromtimestamp(ts_ms / _THOUSAND, tz=UTC).strftime("%m-%d %H:%M UTC")


def fmt_utc_span(start_ms: int, end_ms: int) -> str:
    """不跨天的时间段。例：12-23 07:45 – 08:00 UTC。"""
    begin = fmt_utc(start_ms).removesuffix(" UTC")
    return f"{begin} – {fmt_utc(end_ms).split(' ', 1)[1]}"
