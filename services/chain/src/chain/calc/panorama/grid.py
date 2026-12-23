"""视图的网格：时间列与价格桶。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final

from chain.calc.mathx import floor_bin
from chain.rules.panorama import ViewRules
from contract import PanoramaViewId

__all__ = ["MINUTE_MS", "Grid", "build_grid"]

MINUTE_MS: Final = 60_000


@dataclass(frozen=True, slots=True)
class Grid:
    """一个视图的网格。

    Attributes:
        col_ms: 列宽，毫秒；列左闭右开、按 UTC 对齐。
        start_ms: 第 0 列的起点。
        bin_usd: 价格桶宽。
    """

    id: PanoramaViewId
    col_ms: int
    cols: int
    start_ms: int
    bin_usd: float

    @property
    def end_ms(self) -> int:
        """右边界（不含）：最近一个已走完的列边界。"""
        return self.start_ms + self.cols * self.col_ms

    def has(self, ts_ms: int) -> bool:
        """时刻是否落在视图里。"""
        return self.start_ms <= ts_ms < self.end_ms

    def col(self, ts_ms: int) -> int:
        """时刻所在的列下标。"""
        return (ts_ms - self.start_ms) // self.col_ms

    def bin_index(self, price: float) -> int:
        """价格所在桶的序号。"""
        return math.floor(price / self.bin_usd)

    def bin_px(self, index: int) -> float:
        """桶的下沿价格。"""
        return index * self.bin_usd


def build_grid(view: ViewRules, now_ms: int) -> Grid:
    """右边界取 `now_ms` 按列宽向下取整，所以只含已走完的列。"""
    col_ms = view.col_min * MINUTE_MS
    end_ms = int(floor_bin(now_ms, col_ms))
    return Grid(view.id, col_ms, view.cols, end_ms - view.cols * col_ms, view.bin_usd)
