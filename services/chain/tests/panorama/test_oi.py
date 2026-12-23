"""三所 OI：合并粒度、5 分钟变化量、1 小时点的分摊、列末合计。"""

from __future__ import annotations

import pytest

from chain.calc.panorama.grid import build_grid
from chain.calc.panorama.oi import combine, merge_points, oi_lane, slot_deltas
from chain.domain import OiPoint
from chain.testing import NOW_MS, make_oi_points

from .helpers import MIN, SLOT, rules

HOUR = 60 * MIN
T0 = NOW_MS - HOUR


def test_five_minute_points_win_over_hourly_ones_and_future_is_dropped() -> None:
    hourly = make_oi_points("okx", T0, [100.0, 130.0], res="1h")
    fine = make_oi_points("okx", T0, [101.0, 102.0])
    late = OiPoint("okx", "BTC", NOW_MS + SLOT, 999.0, 1.0, "5m")
    skewed = OiPoint("okx", "BTC", T0 + 7_000, 500.0, 1.0, "5m")
    merged = merge_points([*fine, *hourly, late, skewed], NOW_MS)
    assert merged == {T0: 101.0, T0 + SLOT: 102.0, NOW_MS: 130.0}


def test_adjacent_points_give_the_change_directly() -> None:
    points = merge_points(make_oi_points("okx", T0, [100.0, 103.0, 101.0]), NOW_MS)
    assert slot_deltas(points, {}) == {T0: 3.0, T0 + SLOT: -2.0}


def test_hourly_change_is_spread_by_volume_and_conserved() -> None:
    points = merge_points(make_oi_points("okx", T0, [100.0, 160.0], res="1h"), NOW_MS)
    volumes = {T0 + i * SLOT: float(i + 1) for i in range(12)}
    deltas = slot_deltas(points, volumes)
    assert len(deltas) == 12
    assert deltas[T0 + 11 * SLOT] == pytest.approx(60 * 12 / 78)
    assert sum(deltas.values()) == pytest.approx(60.0)


def test_hourly_change_only_covers_what_five_minute_points_left_open() -> None:
    fine = make_oi_points("okx", T0, [100.0, 110.0])
    hourly = make_oi_points("okx", T0, [100.0, 121.0], res="1h")
    volumes = {T0 + i * SLOT: 1.0 for i in range(12)}
    deltas = slot_deltas(merge_points([*fine, *hourly], NOW_MS), volumes)
    assert deltas[T0] == 10.0
    assert deltas[T0 + SLOT] == pytest.approx(1.0)
    assert sum(deltas.values()) == pytest.approx(21.0)


def test_no_change_without_volume_or_across_long_gaps() -> None:
    hourly = merge_points(make_oi_points("okx", T0, [100.0, 160.0], res="1h"), NOW_MS)
    assert slot_deltas(hourly, {}) == {}
    long_gap = {T0 - HOUR: 100.0, NOW_MS: 160.0}
    assert slot_deltas(long_gap, {T0: 1.0}) == {}


def test_combine_needs_every_venue() -> None:
    assert combine([{1: 1.0, 2: 2.0}, {2: 5.0, 3: 1.0}]) == {2: 7.0}
    assert combine([{1: 1.0}, {}]) == {}
    assert combine([]) == {}


def test_lane_takes_the_value_at_the_column_end() -> None:
    grid = build_grid(rules().views[1], NOW_MS)
    totals = {grid.start_ms: 1.0, grid.start_ms + SLOT: 123_456.0, grid.end_ms: 98_765.0}
    lane = oi_lane(totals, grid, 4)
    assert len(lane) == 48
    assert (lane[0], lane[1], lane[47]) == (123_500.0, None, 98_760.0)
