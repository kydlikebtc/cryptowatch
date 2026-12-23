"""`net` 层与 CVD 泳道：配置的序列的主动净量（全市场推断）。

每根 1 分钟条的净量在它 [低, 高] 覆盖的价格桶之间**等额**摊分，与主终端的成交量分布同一口径。
两个输出来自同一批条，所以没有触发单元上限时，每列单元之和等于该列的 CVD。

几条序列相加，缺了任何一条，剩下的和就不是「合计」：某列里只要有一条序列的分钟不够，整列都不出。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import chain
from typing import Final

from chain.calc.panorama.cells import CellKey, RawCell, rank_cells, tidy
from chain.calc.panorama.grid import MINUTE_MS, Grid
from chain.calc.panorama.series import Series
from chain.domain import MktBar1m

__all__ = ["NetFlow", "build_net"]

_PCT: Final = 100.0

Flow = tuple[MktBar1m, float]
"""一根条与它的净量。"""


@dataclass(frozen=True, slots=True)
class NetFlow:
    """一个视图的主动净量。

    Attributes:
        venues_used: 在该视图里确实提供了买卖量的序列；一条都没有为空。
        cells: 按大小降序的单元，尚未裁剪。
        cvd: 每列净量，长度等于列数；任一参与序列在该列里的分钟不够为 None。
    """

    venues_used: tuple[str, ...]
    cells: tuple[RawCell, ...]
    cvd: tuple[float | None, ...]


def _complete_columns(flows: Sequence[Sequence[Flow]], grid: Grid, min_minutes: float) -> set[int]:
    """每条参与序列都有足够分钟的列。"""
    counts = [Counter(grid.col(bar.open_ms) for bar, _ in rows) for rows in flows]
    return {c for c in range(grid.cols) if all(count[c] >= min_minutes for count in counts)}


def build_net(
    series: Sequence[Series], grid: Grid, digits: int, *, min_cover_pct: float
) -> NetFlow:
    """汇总各序列；缺买卖量的条跳过。

    Args:
        series: 已经用 `align_flows` 对齐过的序列；在这个视图里一根带买卖量的条都没有的不算参与。
        min_cover_pct: 每条参与序列在一列里至少要有这么多比例的分钟带买卖量，否则该列不出。
    """
    known = {
        source.key: [(b, b.net_base) for b in source.settled(grid) if b.net_base is not None]
        for source in series
    }
    flows = {key: rows for key, rows in known.items() if rows}
    whole = _complete_columns(
        tuple(flows.values()), grid, grid.col_ms / MINUTE_MS * min_cover_pct / _PCT
    )
    cells: defaultdict[CellKey, float] = defaultdict(float)
    columns: dict[int, float] = {}
    for bar, net in chain.from_iterable(flows.values()):
        col = grid.col(bar.open_ms)
        if col not in whole:
            continue
        columns[col] = columns.get(col, 0.0) + net
        low, high = grid.bin_index(bar.low), grid.bin_index(bar.high)
        share = net / (high - low + 1)
        for index in range(low, high + 1):
            cells[(col, index)] += share
    ranked = rank_cells({key: (value,) for key, value in cells.items()}, grid, digits)
    cvd = tuple(tidy(columns[c], digits) if c in columns else None for c in range(grid.cols))
    return NetFlow(tuple(flows), ranked, cvd)
