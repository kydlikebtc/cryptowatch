"""在场 lot 的可变工作区：一档 × 一所 × 一侧 × 一个杠杆一本账。

只活在一次 `step_liq_est` / `calibrate` 调用里，进出都是不可变的 `LotBook`。为了让「逐桶推进」与
「一次性重放」逐位相同，任何取整、归一都只由账本自身的内容触发，不由调用边界触发：空账本一律回到
初始乘数；乘数小到会丢精度时才整体归一。
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Final

from chain.calc.liq_est.types import LotBook

__all__ = ["Book"]

_MIN_SCALE: Final = 1e-9
"""公共乘数低于它就整体归一，避免新增量除以极小数丢精度。"""


class Book:
    """按 $50 价位桶与开仓批号归并的 lot。价位桶序号 = ⌊强平价 ÷ 桶宽⌋。"""

    __slots__ = ("_bins", "_edge", "_is_long", "_scale", "_total", "_width")

    def __init__(self, *, is_long: bool, width: float) -> None:
        self._is_long = is_long
        self._width = width
        self._bins: dict[int, dict[int, tuple[float, float]]] = {}
        self._scale = 1.0
        self._total = 0.0
        self._edge = 0  # 最靠近现价的非空桶的界（多头是上界、空头是下界），只用来少扫几个桶

    @classmethod
    def thaw(cls, frozen: LotBook, width: float) -> Book:
        """由状态恢复；`cells` 已按 (桶, 批号) 升序。"""
        book = cls(is_long=frozen.side == "long", width=width)
        for index, cohort, price, usd in frozen.cells:
            book._bins.setdefault(index, {})[cohort] = (price, usd)
        book._scale, book._total = frozen.scale, frozen.total_usd
        if book._bins:
            book._edge = max(book._bins) if book._is_long else min(book._bins)
        return book

    @property
    def is_empty(self) -> bool:
        """没有任何在场 lot。"""
        return not self._bins

    @property
    def usd(self) -> float:
        """在场名义额（权重 1）。"""
        return max(0.0, self._total * self._scale)

    def frozen_parts(self) -> tuple[float, float, tuple[tuple[int, int, float, float], ...]]:
        """`(scale, total_usd, cells)`，供写回状态。"""
        cells = tuple(
            (index, cohort, *self._bins[index][cohort])
            for index in sorted(self._bins)
            for cohort in sorted(self._bins[index])
        )
        return self._scale, self._total, cells

    def by_bin(self) -> dict[int, float]:
        """价位桶序号 → 在场名义额。"""
        scale = self._scale
        return {
            index: sum(usd for _, usd in cells.values()) * scale
            for index, cells in self._bins.items()
        }

    def add(self, price: float, usd: float, cohort: int) -> None:
        """登记一笔新 lot。"""
        if usd <= 0:
            return
        if self._scale < _MIN_SCALE:
            self._rebase()
        amount = usd / self._scale
        index = math.floor(price / self._width)
        cells = self._bins.setdefault(index, {})
        known = cells.get(cohort)
        if known is not None:
            merged = known[1] + amount
            price = (known[0] * known[1] + price * amount) / merged
            cells[cohort] = (price, merged)
        else:
            cells[cohort] = (price, amount)
        if len(self._bins) == 1:
            self._edge = index
        else:
            self._edge = max(self._edge, index) if self._is_long else min(self._edge, index)
        self._total += amount

    def multiply(self, factor: float) -> None:
        """全部 lot 乘以同一个系数；系数为 0 即清空。空账本不变。"""
        if not self._bins:
            return
        if factor <= 0:
            self._reset()
        else:
            self._scale *= factor

    def is_touched(self, price: float) -> bool:
        """有没有会被 `price` 触及的 lot（多头看最低价、空头看最高价）。"""
        return any(
            self._reached(cell_price, price)
            for index in self._candidates(price)
            for cell_price, _ in self._bins.get(index, {}).values()
        )

    def sweep(self, price: float) -> dict[int, float]:
        """移除被 `price` 触及的 lot，返回 价位桶序号 → 被移除的名义额。"""
        removed: dict[int, float] = {}
        scale = self._scale
        last = self._edge
        for index in self._candidates(price):
            last = index
            cells = self._bins.get(index)
            if cells is None:
                continue
            hit = {c: cell for c, cell in cells.items() if self._reached(cell[0], price)}
            if not hit:
                continue
            amount = sum(usd for _, usd in hit.values())
            removed[index] = amount * scale
            self._total -= amount
            self._keep(index, {c: cell for c, cell in cells.items() if c not in hit})
        self._edge = last
        if not self._bins:
            self._reset()
        return removed

    def drop_before(self, cohort: int) -> None:
        """丢掉开仓批号早于 `cohort` 的 lot（超出窗口）。"""
        stale = [index for index, cells in self._bins.items() if min(cells) < cohort]
        if not stale:
            return
        for index in stale:
            self._keep(index, {c: v for c, v in self._bins[index].items() if c >= cohort})
        if self._bins:
            self._total = math.fsum(self._amounts())
        else:
            self._reset()

    def _candidates(self, price: float) -> Iterable[int]:
        """可能被触及的桶，从最靠近现价的一侧往外；空账本或够不着时为空。"""
        if not self._bins:
            return ()
        limit = math.floor(price / self._width)
        if self._is_long:
            return range(self._edge, limit - 1, -1)
        return range(self._edge, limit + 1)

    def _reached(self, liq_price: float, price: float) -> bool:
        return liq_price >= price if self._is_long else liq_price <= price

    def _keep(self, index: int, cells: dict[int, tuple[float, float]]) -> None:
        if cells:
            self._bins[index] = cells
        else:
            del self._bins[index]

    def _amounts(self) -> Iterable[float]:
        return (usd for cells in self._bins.values() for _, usd in cells.values())

    def _rebase(self) -> None:
        self._bins = {
            index: {cohort: (price, usd * self._scale) for cohort, (price, usd) in cells.items()}
            for index, cells in self._bins.items()
        }
        self._scale = 1.0
        self._total = math.fsum(self._amounts())

    def _reset(self) -> None:
        self._bins, self._scale, self._total = {}, 1.0, 0.0
