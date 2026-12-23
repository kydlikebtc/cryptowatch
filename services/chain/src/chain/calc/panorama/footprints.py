"""`hl` 层（被追踪大户，实测）与 `big` 层（大额主动成交）。"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from chain.calc.panorama.cells import CellKey, RawCell, rank_cells
from chain.calc.panorama.grid import Grid
from chain.domain import BigTradeCell, CexVenue, HlTrackedTrade

__all__ = ["build_big", "build_hl"]


def _components(prev: float, new: float) -> tuple[float, float, float, float]:
    """`(多加, 多减, 空加, 空减)`：由成交前后的带符号仓位相减；反手自然拆成旧方向减、新方向加。"""
    longs = max(new, 0.0) - max(prev, 0.0)
    shorts = max(-new, 0.0) - max(-prev, 0.0)
    return max(longs, 0.0), max(-longs, 0.0), max(shorts, 0.0), max(-shorts, 0.0)


def _accumulate(acc: dict[CellKey, list[float]], key: CellKey, values: Sequence[float]) -> None:
    slot = acc.setdefault(key, [0.0] * len(values))
    slot[:] = [a + b for a, b in zip(slot, values, strict=True)]


def build_hl(
    trades: Iterable[HlTrackedTrade], grid: Grid, min_pos_usd: float, digits: int
) -> tuple[RawCell, ...]:
    """成交前或成交后名义额（按成交价折算）不小于 `min_pos_usd` 的成交，按大小降序的单元。"""
    acc: dict[CellKey, list[float]] = {}
    for trade in trades:
        prev, new = trade.prev_size_base, trade.new_size_base
        if not grid.has(trade.ts_ms) or max(abs(prev), abs(new)) * trade.price < min_pos_usd:
            continue
        key = (grid.col(trade.ts_ms), grid.bin_index(trade.price))
        _accumulate(acc, key, _components(prev, new))
    return rank_cells(acc, grid, digits)


def build_big(
    cells: Iterable[BigTradeCell], venues: Sequence[CexVenue], grid: Grid, digits: int
) -> tuple[RawCell, ...]:
    """启用场所的分档累计合并到视图的列与价格桶，三档分开；按大小降序。"""
    acc: dict[CellKey, list[float]] = {}
    for cell in cells:
        if cell.venue in venues and grid.has(cell.open_ms):
            key = (grid.col(cell.open_ms), grid.bin_index(cell.price_bin), cell.tier)
            _accumulate(acc, key, (cell.buy_base, cell.sell_base))
    return rank_cells(acc, grid, digits)
