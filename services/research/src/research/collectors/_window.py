"""把请求区间切成一页一页的窗口：按周期对齐，每页的行数不超过接口单页上限。

用「起止都给的定长窗口」而不是「给起点、看返回了多少条」来翻页：各所在起止同时给出、数据又超过
单页上限时返回最早还是最新的一批并不一致（Bybit 是最新的），定长窗口与排序无关，中间也不会漏。
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["Window", "closed_window", "snapshot_window"]


@dataclass(frozen=True, slots=True)
class Window:
    """一页请求的区间 `[start_ms, end_ms)`，两端都按周期对齐；`next_ms` 同 `Page.next_ms`。"""

    start_ms: int
    end_ms: int
    next_ms: int | None

    def holds(self, ts_ms: int) -> bool:
        """时刻是否在窗口内。"""
        return self.start_ms <= ts_ms < self.end_ms


def _cut(first: int, stop: int, step_ms: int, max_rows: int) -> Window | None:
    if first >= stop:
        return None
    end = min(first + max_rows * step_ms, stop)
    return Window(first, end, end if end < stop else None)


def _align_up(ts_ms: int, step_ms: int) -> int:
    return -(-ts_ms // step_ms) * step_ms


def closed_window(start_ms: int, end_ms: int, step_ms: int, max_rows: int) -> Window | None:
    """K 线用：开盘时刻 ≥ `start_ms` 且**收盘时刻 ≤ `end_ms`** 的最早一页；没有为 None。

    `end_ms` 不晚于当前时刻，所以窗口里不会有没收盘的条。
    """
    stop = end_ms // step_ms * step_ms
    return _cut(_align_up(start_ms, step_ms), stop, step_ms, max_rows)


def snapshot_window(start_ms: int, end_ms: int, step_ms: int, max_rows: int) -> Window | None:
    """整点快照用：时刻落在 `[start_ms, end_ms)` 的最早一页；没有为 None。"""
    stop = _align_up(end_ms, step_ms)
    return _cut(_align_up(start_ms, step_ms), stop, step_ms, max_rows)
