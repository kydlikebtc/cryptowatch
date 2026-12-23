"""`quad` 层：四象限足迹（全市场推断）。

以 5 分钟为单位：价格方向取主序列的收盘 − 开盘，CVD 取参与序列之和，与 ΔOI 一起归为开多 / 平多 /
开空 / 平空，把 |ΔOI| 记入该 5 分钟典型价所在的价格桶。主序列缺分钟、或任一参与序列的买卖量不全，
这个桶的方向就不可信，按「不明」处理：不入图，占比写进 `unknown_pct`。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import groupby
from typing import Final

from chain.calc.mathx import Quadrant, quadrant
from chain.calc.panorama.cells import CellKey, RawCell, rank_cells
from chain.calc.panorama.grid import MINUTE_MS, Grid
from chain.calc.panorama.oi import SLOT_MS
from chain.calc.panorama.series import Series
from chain.domain import MktBar1m

__all__ = ["QuadCells", "QuadSlot", "build_quad", "build_slots", "slot_volumes"]

_KINDS: Final[tuple[Quadrant, ...]] = ("open_long", "close_long", "open_short", "close_short")
"""单元里四个分量的顺序（契约 `QuadCell`）。"""
_BARS_PER_SLOT: Final = SLOT_MS // MINUTE_MS
_PCT: Final = 100.0
_PCT_DECIMALS: Final = 2


@dataclass(frozen=True, slots=True)
class QuadSlot:
    """一个 5 分钟桶的归因。

    Attributes:
        size: |ΔOI|，启用场所合计，币数量。
        px: 典型价 (高 + 低 + 收) ÷ 3；方向不明时可能为 None。
    """

    open_ms: int
    size: float
    kind: Quadrant
    px: float | None


@dataclass(frozen=True, slots=True)
class QuadCells:
    """一个视图的四象限单元（按大小降序，尚未裁剪）与方向不明的占比。"""

    unknown_pct: float | None
    cells: tuple[RawCell, ...]


def _by_slot(series: Series) -> dict[int, tuple[MktBar1m, ...]]:
    grouped = groupby(series.bars, key=lambda b: b.open_ms - b.open_ms % SLOT_MS)
    return {start: tuple(bars) for start, bars in grouped}


def slot_volumes(series: Series) -> dict[int, float]:
    """5 分钟桶起点 → 成交量。"""
    return {start: math.fsum(b.vol_base for b in bars) for start, bars in _by_slot(series).items()}


def _flow(bars: Sequence[MktBar1m]) -> float | None:
    """一条序列在一个桶里的净量；分钟不全或缺买卖量为 None。"""
    nets = [b.net_base for b in bars if b.net_base is not None]
    return math.fsum(nets) if len(nets) == _BARS_PER_SLOT else None


def _classify(
    open_ms: int, delta: float, bars: Sequence[MktBar1m], flows: Sequence[float | None]
) -> QuadSlot:
    if len(bars) != _BARS_PER_SLOT:
        return QuadSlot(open_ms, abs(delta), "unknown", None)
    cvd = math.fsum(f or 0.0 for f in flows) if flows and None not in flows else None
    close = bars[-1].close
    kind = quadrant(close - bars[0].open, delta, cvd)
    px = (max(b.high for b in bars) + min(b.low for b in bars) + close) / 3
    return QuadSlot(open_ms, abs(delta), kind, px)


def build_slots(
    primary: Series, flows: Sequence[Series], deltas: Mapping[int, float]
) -> tuple[QuadSlot, ...]:
    """给每个有 ΔOI 的 5 分钟桶归因，升序；六个视图共用同一份结果。

    `flows` 是已经用 `align_flows` 对齐过的参与序列，缺了哪一条都不判方向。
    """
    price_bars = _by_slot(primary)
    flow_bars = [_by_slot(series) for series in flows]
    return tuple(
        _classify(start, delta, price_bars.get(start, ()),
                  [_flow(bars.get(start, ())) for bars in flow_bars])
        for start, delta in sorted(deltas.items())
    )  # fmt: skip


def build_quad(slots: Sequence[QuadSlot], grid: Grid, digits: int) -> QuadCells | None:
    """把整桶都在视图里的归因按列与价格桶累计；视图里一个 ΔOI 都没有为 None。"""
    inside = [s for s in slots if grid.has(s.open_ms) and s.open_ms + SLOT_MS <= grid.end_ms]
    if not inside:
        return None
    acc: dict[CellKey, list[float]] = {}
    unknown = 0.0
    for slot in inside:
        if slot.kind == "unknown" or slot.px is None:
            unknown += slot.size
            continue
        key = (grid.col(slot.open_ms), grid.bin_index(slot.px))
        acc.setdefault(key, [0.0] * len(_KINDS))[_KINDS.index(slot.kind)] += slot.size
    total = math.fsum(s.size for s in inside)
    share = round(min(unknown / total, 1.0) * _PCT, _PCT_DECIMALS) if total > 0 else None
    return QuadCells(share, rank_cells(acc, grid, digits))
