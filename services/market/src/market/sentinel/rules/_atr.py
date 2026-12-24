"""规则共用的 1H ATR14（纯函数）：只用某个时刻之前已收盘的 1H 条现算。"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise
from typing import Final

from market.domain_p2 import BarAgg

__all__ = ["ATR_PERIOD", "ATR_TAIL_BARS", "atr_before"]

ATR_PERIOD: Final = 14
"""规格口径：1H ATR14（Wilder）。哨兵规则的阈值键在地基阶段已定稿，周期不单列成键。"""
ATR_TAIL_BARS: Final = 10 * ATR_PERIOD + 1
"""ATR 只用窗口起点之前最近这么多根 1H 条现算：Wilder 平滑 9 个周期后种子的影响已不足万分之一，
结果因此不随运行时给的历史长短而变（线上与回放同一口径），求值开销也有上界。"""


def _wilder_atr(bars: Sequence[BarAgg], period: int) -> float | None:
    """Wilder ATR：前 `period` 个 TR 取均值，之后平滑；不足 `period + 1` 根为 None。

    与 `market.calc.kpi.wilder_atr` 同一算法（那个函数的入参是 `BarHtf`）。
    """
    if len(bars) < period + 1:
        return None
    ranges = [
        max(cur.high - cur.low, abs(cur.high - prev.close), abs(cur.low - prev.close))
        for prev, cur in pairwise(bars)
    ]
    atr = sum(ranges[:period]) / period
    for true_range in ranges[period:]:
        atr = (atr * (period - 1) + true_range) / period
    return atr


def atr_before(bars: Sequence[BarAgg], before_ms: int) -> float | None:
    """`before_ms` 之前已收盘的 1H 条算出的 ATR——急动所在的那一小时不参与自己的触发线。"""
    end = len(bars)
    while end > 0 and bars[end - 1].close_ms > before_ms:
        end -= 1
    return _wilder_atr(bars[max(0, end - ATR_TAIL_BARS) : end], ATR_PERIOD)
