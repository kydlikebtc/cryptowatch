"""单元的取整、排序、上限与体积分配。"""

from __future__ import annotations

import json
import logging

import pytest

from chain.calc.panorama.cells import CellKey, cap_cells, fit_cap, rank_cells, tidy, top_cells
from chain.calc.panorama.grid import build_grid
from chain.testing import NOW_MS

from .helpers import rules

GRID = build_grid(rules().views[0], NOW_MS)


def test_tidy_keeps_significant_digits_and_drops_float_noise() -> None:
    assert tidy(1_234.56, 4) == 1_235.0
    assert tidy(-0.0123456, 4) == -0.01235
    assert tidy(0.1 + 0.2 - 0.3, 4) == 0.0


def test_ranking_is_by_total_size_then_by_key() -> None:
    acc: dict[CellKey, tuple[float, ...]] = {
        (3, 485): (1.0, 4.0),
        (1, 486): (6.0, 0.0),
        (1, 485): (0.0, 5.0),
        (2, 485): (0.0, 0.0),
    }
    assert rank_cells(acc, GRID, 4) == (
        (1, 97_200.0, 6.0, 0.0),
        (1, 97_000.0, 0.0, 5.0),
        (3, 97_000.0, 1.0, 4.0),
    )


def test_cap_drops_the_smallest_and_logs_how_many(caplog: pytest.LogCaptureFixture) -> None:
    ranked = rank_cells({(i, 485): (float(i + 1),) for i in range(10)}, GRID, 4)
    with caplog.at_level(logging.INFO, logger="chain.calc.panorama.cells"):
        kept = cap_cells(ranked, 4, view="1h", layer="net")
        assert cap_cells(kept, 4, view="1h", layer="net") == kept
    assert [c[2] for c in kept] == [10.0, 9.0, 8.0, 7.0]
    (record,) = [r for r in caplog.records if r.getMessage() == "panorama_cells_capped"]
    assert record.ctx == {"view": "1h", "layer": "net", "kept": 4, "dropped": 6}  # type: ignore[attr-defined]


def test_output_is_in_grid_order() -> None:
    ranked = ((5, 97_000.0, 9.0), (1, 97_200.0, 8.0), (1, 97_000.0, 7.0), (0, 97_000.0, 1.0))
    assert top_cells(ranked, 3) == (
        (1, 97_000.0, 7.0),
        (1, 97_200.0, 8.0),
        (5, 97_000.0, 9.0),
    )


def test_budget_is_shared_by_rank() -> None:
    big = tuple((i, 97_000.0, 100.0 - i) for i in range(50))
    small = tuple((i, 97_000.0, 1.0) for i in range(5))
    layers = [big, small]

    def size(cap: int) -> int:
        kept = [c for layer in layers for c in layer[:cap]]
        return sum(len(json.dumps(c, separators=(",", ":"))) + 1 for c in kept)

    for budget in (0, size(1) - 1, size(1), size(7), size(7) + 3, size(50), 10**9):
        cap = fit_cap(layers, budget)
        assert size(cap) <= budget
        assert cap == 50 or size(cap + 1) > budget
    assert fit_cap([], 100) == 0
