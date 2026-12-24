"""被追踪地址的加仓统计：与手算逐项核对，户数下限与窗口边界。"""

from __future__ import annotations

import pytest

from chain.calc.panorama import EntryFill, build_panorama_block
from chain.calc.panorama.entries import build_entry_stats
from chain.calc.panorama.grid import build_grid
from chain.testing import NOW_MS, assert_no_full_address, synthetic_address
from contract import PANORAMA_VIEWS, PositionSide

from .helpers import MIN, inputs, rules, view

RULES = rules()
DAY = build_grid(RULES.views[3], NOW_MS)
REF = 100_000.0


def fill(
    who: int, side: PositionSide, price: float, size: float, *, ago_min: int = 10
) -> EntryFill:
    return EntryFill(NOW_MS - ago_min * MIN, synthetic_address(who), side, price, size)


LONGS = (
    fill(1, "long", 101_000.0, 2.0),
    fill(2, "long", 99_000.0, 1.0),
    fill(3, "long", 100_000.0, 4.0),  # 正好等于参考价：不算亏损一侧
    fill(4, "long", 102_000.0, 0.5),
    fill(5, "long", 98_000.0, 2.5),
)


def test_matches_the_numbers_worked_out_by_hand() -> None:
    """总量 10；均价 = (202000+99000+400000+51000+245000)/10；被套 = 2.5 × 10 万。"""
    stats = build_entry_stats(LONGS, DAY, REF, 5, 4)
    assert stats is not None
    assert (stats.ref_px, stats.short) == (REF, None)
    assert stats.long is not None
    assert stats.long.avg_px == pytest.approx(99_700.0)
    assert stats.long.add_btc == pytest.approx(10.0)
    assert stats.long.trapped_usd_m == pytest.approx(0.25)
    assert stats.long.n == 5


def test_short_side_is_trapped_below_the_reference() -> None:
    shorts = tuple(fill(f, "short", 97_000.0 + 1_000 * f, 1.0) for f in range(1, 6))
    stats = build_entry_stats(shorts, DAY, REF, 5, 4)
    assert stats is not None
    assert stats.long is None
    assert stats.short is not None
    # 98000、99000 低于参考价，100000 正好相等不算
    assert stats.short.trapped_usd_m == pytest.approx(0.2)
    assert stats.short.avg_px == pytest.approx(100_000.0)


def test_nothing_trapped_is_zero_not_null() -> None:
    cheap = tuple(fill(i, "long", 90_000.0, 1.0) for i in range(5))
    stats = build_entry_stats(cheap, DAY, REF, 5, 4)
    assert stats is not None
    assert stats.long is not None
    assert stats.long.trapped_usd_m == 0


def test_holders_are_counted_once_and_compared_with_the_floor() -> None:
    again = (*LONGS[:4], fill(1, "long", 95_000.0, 3.0))
    assert build_entry_stats(again, DAY, REF, 5, 4) is None
    stats = build_entry_stats(again, DAY, REF, 4, 4)
    assert stats is not None
    assert stats.long is not None
    assert stats.long.n == 4


def test_window_is_the_closed_columns_only() -> None:
    edge = fill(5, "long", 98_000.0, 2.5, ago_min=1_440)
    assert edge.ts_ms == DAY.start_ms
    assert build_entry_stats((edge, *LONGS[:4]), DAY, REF, 5, 4) is not None
    early = fill(5, "long", 98_000.0, 2.5, ago_min=1_441)
    assert build_entry_stats((early, *LONGS[:4]), DAY, REF, 5, 4) is None
    running = fill(5, "long", 98_000.0, 2.5, ago_min=0)
    assert build_entry_stats((*LONGS[:4], running), DAY, REF, 5, 4) is None


def test_tiny_amounts_stay_positive() -> None:
    dust = tuple(fill(i, "long", 100_001.0, 1e-8) for i in range(5))
    stats = build_entry_stats(dust, DAY, REF, 5, 4)
    assert stats is not None
    assert stats.long is not None
    assert stats.long.add_btc > 0


def test_block_reports_each_view_by_its_own_window() -> None:
    fills = (*(fill(i, "short", 101_000.0, 1.0, ago_min=3_000) for i in range(5)), *LONGS)
    block = build_panorama_block(inputs(entries=fills, hl_mark_px=REF), RULES)
    for view_id in PANORAMA_VIEWS:
        stats = view(block, view_id).hl_entry
        assert stats is not None
        assert stats.long is not None
        assert (stats.short is not None) == (view_id in ("72h", "7d"))
    assert_no_full_address(block)


@pytest.mark.parametrize(("entries", "mark"), [(None, REF), ((), REF), (LONGS, None)])
def test_block_leaves_it_null_without_data_or_mark(
    entries: tuple[EntryFill, ...] | None, mark: float | None
) -> None:
    block = build_panorama_block(inputs(entries=entries, hl_mark_px=mark), RULES)
    assert all(v.hl_entry is None for v in block.views)


def test_floor_comes_from_the_rule_file() -> None:
    assert RULES.hl.entry_min_addresses == 5
    lower = RULES.hl.model_copy(update={"entry_min_addresses": 6})
    block = build_panorama_block(inputs(entries=LONGS, hl_mark_px=REF), rules(hl=lower))
    assert all(v.hl_entry is None for v in block.views)
