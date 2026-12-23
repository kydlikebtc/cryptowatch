"""视图网格：右边界取整、列下标、价格桶。"""

from __future__ import annotations

import pytest

from chain.calc.panorama.grid import build_grid
from chain.testing import NOW_MS

from .helpers import MIN, rules

VIEWS = {v.id: v for v in rules().views}


@pytest.mark.parametrize("view_id", list(VIEWS))
@pytest.mark.parametrize("offset_ms", [0, 1, 7 * MIN + 13_000, 119 * MIN + 59_999])
def test_right_edge_is_the_last_closed_column(view_id: str, offset_ms: int) -> None:
    now_ms = NOW_MS + offset_ms
    grid = build_grid(VIEWS[view_id], now_ms)  # type: ignore[index]
    assert grid.start_ms % grid.col_ms == 0
    assert grid.end_ms == grid.start_ms + grid.cols * grid.col_ms
    assert 0 <= now_ms - grid.end_ms < grid.col_ms


def test_columns_are_half_open() -> None:
    grid = build_grid(VIEWS["4h"], NOW_MS)
    assert grid.col(grid.start_ms) == 0
    assert grid.col(grid.start_ms + 5 * MIN - 1) == 0
    assert grid.col(grid.start_ms + 5 * MIN) == 1
    assert grid.has(grid.start_ms)
    assert grid.has(grid.end_ms - 1)
    assert not grid.has(grid.end_ms)
    assert not grid.has(grid.start_ms - 1)


def test_price_bins_are_lower_edges() -> None:
    grid = build_grid(VIEWS["12h"], NOW_MS)
    assert grid.bin_px(grid.bin_index(97_249.9)) == 97_000.0
    assert grid.bin_px(grid.bin_index(97_250.0)) == 97_250.0
