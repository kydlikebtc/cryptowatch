"""按时间取窗口的小工具（纯函数）：最近一个已收盘窗口、往前若干天的同时段窗口。

约定：`bars` 是同一序列、同一周期、按 `open_ms` 升序的已收盘聚合条（`Snapshot.bars` 的口径），
可以有缺口。窗口内条数不齐就不算数——不拿残缺窗口冒充。查找用二分，不为每次求值建索引。
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Sequence

from market.domain_p2 import TIMEFRAME_MS, BarAgg
from market.sentinel.rules._shared import DAY_MS

__all__ = ["BarWindow", "same_slot_windows", "trailing_window"]

BarWindow = tuple[BarAgg, ...]
"""一个条数齐全、首尾相接的窗口，升序。"""


def _open_ms(bar: BarAgg) -> int:
    return bar.open_ms


def _span(bars: Sequence[BarAgg], start_ms: int, count: int, step_ms: int) -> BarWindow | None:
    """从 `start_ms` 起连续 `count` 根；缺任何一根返回 None。"""
    first = bisect_left(bars, start_ms, key=_open_ms)
    chunk = tuple(bars[first : first + count])
    if len(chunk) < count:
        return None
    if any(bar.open_ms != start_ms + i * step_ms for i, bar in enumerate(chunk)):
        return None
    return chunk


def trailing_window(bars: Sequence[BarAgg], window_ms: int, now_ms: int) -> BarWindow | None:
    """以最后一根条的收盘时刻为右端、长 `window_ms` 的窗口。

    以下情况返回 None（都不该出候选）：
    - 没有条，或窗口长度不是一根条长度的正整数倍；
    - 最后一根条的收盘时刻晚于 `now_ms`（不该出现的未来数据）；
    - 已不新鲜：`now_ms` 距收盘已满一根条的长度——下一根本该收盘了却没来，说明数据断档，
      这时再报旧窗口既晚又会在去重期过后重复；
    - 窗口内缺条。
    """
    if not bars:
        return None
    last = bars[-1]
    step_ms = TIMEFRAME_MS[last.timeframe]
    count, rest = divmod(window_ms, step_ms)
    if count < 1 or rest:
        return None
    end_ms = last.close_ms
    if end_ms > now_ms or now_ms - end_ms >= step_ms:
        return None
    return _span(bars, end_ms - window_ms, count, step_ms)


def same_slot_windows(
    bars: Sequence[BarAgg], window: BarWindow, days: int
) -> tuple[BarWindow, ...]:
    """`window` 往前第 1 … `days` 天同一 UTC 时段的窗口，由近到远；条数不齐的那天跳过。"""
    if not window:
        return ()
    step_ms = TIMEFRAME_MS[window[0].timeframe]
    start_ms = window[0].open_ms
    found = (
        _span(bars, start_ms - day * DAY_MS, len(window), step_ms) for day in range(1, days + 1)
    )
    return tuple(chunk for chunk in found if chunk is not None)
