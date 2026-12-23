"""计算器共用的小工具：按时刻取最近的点、变化百分比。纯函数。"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable, Sequence
from typing import Final

__all__ = ["HOUR_MS", "MINUTE_MS", "PCT", "nearest", "pct_change"]

MINUTE_MS: Final = 60_000
HOUR_MS: Final = 3_600_000
PCT: Final = 100.0


def nearest[T](
    items: Sequence[T], target_ms: int, tolerance_ms: float, ts: Callable[[T], int]
) -> T | None:
    """取时刻最接近 `target_ms` 的一项；偏差超过 `tolerance_ms` 时为 None。

    Args:
        items: 按 `ts` 升序的序列。
        target_ms: 目标时刻。
        tolerance_ms: 允许的最大偏差（含）。
        ts: 取一项的时刻。

    Returns:
        最近的一项；前后两项等距时取较早的一项；序列为空或都超出容差为 None。
    """
    index = bisect_left(items, target_ms, key=ts)
    candidates = items[max(index - 1, 0) : index + 1]
    best: T | None = None
    best_gap: float | None = None
    for item in candidates:
        gap = abs(ts(item) - target_ms)
        if gap <= tolerance_ms and (best_gap is None or gap < best_gap):
            best, best_gap = item, gap
    return best


def pct_change(current: float, past: float) -> float | None:
    """`(current ÷ past − 1) × 100`；`past ≤ 0` 时为 None（不做除零，也不给无意义的比例）。"""
    if past <= 0:
        return None
    return (current / past - 1) * PCT
