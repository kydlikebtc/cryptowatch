"""回放用的假时间：`sleep` 直接把时钟拨过去；以及独立于被测代码的记账核对。"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Sequence

from chain.testing import NOW_MS, ManualClock

__all__ = ["Grant", "SimTime", "peak_in_window", "peaks_by_category"]

Grant = tuple[int, int, str]
"""(放行时刻, 权重, 类别)。"""


class SimTime:
    """一只可拨的时钟加上配套的 `sleep`；记下每次睡了多久。"""

    def __init__(self, start_ms: int = NOW_MS) -> None:
        self.clock = ManualClock(start_ms)
        self.slept: list[float] = []

    @property
    def now_ms(self) -> int:
        return self.clock.now_ms()

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.clock.advance(math.ceil(seconds * 1000))


def peak_in_window(grants: Iterable[Grant], window_ms: int = 60_000) -> int:
    """任意长 `window_ms` 的窗口里放行权重的最大值（逐笔滑动，两端都含）。"""
    rows: Sequence[Grant] = list(grants)
    peak = total = left = 0
    for ts_ms, cost, _ in rows:
        total += cost
        while rows[left][0] < ts_ms - window_ms:
            total -= rows[left][1]
            left += 1
        peak = max(peak, total)
    return peak


def peaks_by_category(grants: Iterable[Grant], window_ms: int = 60_000 - 1) -> dict[str, int]:
    """分类别的同一口径；窗口取左开右闭的 60 秒，与账本一致。"""
    groups: dict[str, list[Grant]] = defaultdict(list)
    for grant in grants:
        groups[grant[2]].append(grant)
    return {name: peak_in_window(rows, window_ms) for name, rows in groups.items()}
