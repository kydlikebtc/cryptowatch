"""因子函数共用的取数小工具：现价、时效检查、小时格、Wilder ATR。全部只看 t 及以前。

取不到时返回原因代码（`Reason` 字符串）而不是 None，调用处用 `isinstance(x, str)` 区分后
直接 `return RawResult.missing(x)`，原因不会在中途丢掉。
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise
from typing import Final

from quant.asof import AsOf
from quant.factors.spec import Reason
from quant.series import DAY_MS, HOUR_MS, TF_MS, Bar, Point, Tf, bucket_open

__all__ = [
    "STALE_LOOKBACK_MS",
    "atr_at",
    "grid_point",
    "hour_slots",
    "latest_point",
    "price_at",
    "wilder_atr",
]

STALE_LOOKBACK_MS: Final = 30 * DAY_MS
"""区分 `stale_input` 与 `no_data` 时回看的范围：这段时间里有过数据算过期，完全没有算无数据。"""
_WHOLE_BAR: Final = 1.0
"""现价所在的 15m 条要求的覆盖度：每一分钟都在。这是口径，不是可调的阈值。"""


def latest_point(reader: AsOf, metric: str, t_ms: int, max_age_ms: int) -> Point | Reason:
    """t 时刻能看到的最新一个点；它的可得时刻必须在 `(t − max_age_ms, t]` 内。

    Returns:
        点；或 `stale_input`（30 天内有过点但都太旧）/ `no_data`（30 天内一个点都没有）。
    """
    recent = reader.points(metric, t_ms - max_age_ms, t_ms)
    if recent:
        return recent[-1]
    older = reader.points(metric, t_ms - max(STALE_LOOKBACK_MS, max_age_ms), t_ms)
    return "stale_input" if older else "no_data"


def grid_point(reader: AsOf, metric: str, t_ms: int) -> Point | Reason:
    """可得时刻恰好等于 t 的点（`p2.*` 一类整点序列用）：缺这一格就是缺，不拿上一格顶替。"""
    return latest_point(reader, metric, t_ms, 1)


def price_at(reader: AsOf, venue: str, market: str, t_ms: int) -> float | Reason:
    """t 时刻的价格：收盘时刻恰好等于 t 的 15m 条的收盘价，美元。

    那根条必须一分钟都不缺：残缺条的「收盘价」是它最后一根有数据的分钟的，可能已经旧了十几分钟，
    和另一条完整的序列相减会凑出不存在的基差或涨跌。缺的是中间还是末尾分不出来，一律判缺。

    Returns:
        价格；或 `low_coverage`（最后一根缺分钟）/ `stale_input`（近一天有条但缺最后一根）/
        `no_data`（近一天一根都没有）。
    """
    bars = reader.bars(venue, market, "15m", t_ms - DAY_MS, t_ms)
    if not bars:
        return "no_data"
    last = bars[-1]
    if last.close_ms != t_ms:
        return "stale_input"
    return last.close if last.coverage >= _WHOLE_BAR else "low_coverage"


def hour_slots(
    reader: AsOf, venue: str, market: str, t_ms: int, hours: int
) -> tuple[Bar | None, ...]:
    """t 之前 `hours` 个小时格的 1h 条，升序，最后一格收盘在 t；没有条的格为 None。

    是否采用覆盖度不足的条（`Bar.coverage`）由调用方按 `min_coverage` 判断。
    """
    start_ms = t_ms - hours * HOUR_MS
    slots: list[Bar | None] = [None] * hours
    for bar in reader.bars(venue, market, "1h", start_ms, t_ms):
        slots[(bar.open_ms - start_ms) // HOUR_MS] = bar
    return tuple(slots)


def wilder_atr(bars: Sequence[Bar], period: int) -> float | None:
    """Wilder ATR，美元：前 `period` 个真实波幅取均值，之后 `(ATR × (period − 1) + TR) ÷ period`。

    与行情终端 KPI 条的 ATR14 同一算法。`bars` 须升序且连续；少于 `period + 1` 根为 None。
    """
    if period < 1:
        raise ValueError(f"period 必须为正整数: {period}")
    if len(bars) < period + 1:
        return None
    ranges = [
        max(bar.high - bar.low, abs(bar.high - prev.close), abs(bar.low - prev.close))
        for prev, bar in pairwise(bars)
    ]
    atr = sum(ranges[:period]) / period
    for true_range in ranges[period:]:
        atr = (atr * (period - 1) + true_range) / period
    return atr


def _contiguous_tail(bars: Sequence[Bar]) -> Sequence[Bar]:
    start = len(bars) - 1
    while start > 0 and bars[start - 1].close_ms == bars[start].open_ms:
        start -= 1
    return bars[start:]


def atr_at(
    reader: AsOf, venue: str, market: str, tf: Tf, t_ms: int, *, period: int, warmup_bars: int
) -> float | Reason:
    """t 时刻「最后一根已收盘」处的 ATR，美元。

    Args:
        tf: ATR 所在周期；t 不是该周期的边界时用 t 之前最近收盘的那一根。
        period: ATR 周期（14）。
        warmup_bars: 读取的根数（Wilder 平滑需要预热）；固定根数保证同一个 t 的结果只由数据决定。

    Returns:
        ATR；或 `no_data`（没有条）/ `stale_input`（缺最后一根已收盘的条）/
        `low_coverage`（末段连续的条不足 `period + 1` 根）。
    """
    end_ms = bucket_open(t_ms, tf)
    bars = reader.bars(venue, market, tf, end_ms - warmup_bars * TF_MS[tf], end_ms)
    if not bars:
        return "no_data"
    if bars[-1].close_ms != end_ms:
        return "stale_input"
    atr = wilder_atr(_contiguous_tail(bars), period)
    return "low_coverage" if atr is None else atr
