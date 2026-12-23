"""主动净量层与 CVD 泳道。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from chain.calc.panorama.grid import Grid, build_grid
from chain.calc.panorama.net import NetFlow, build_net
from chain.calc.panorama.series import align_flows, load_series
from chain.domain import MktBar1m
from chain.testing import NOW_MS

from .helpers import MIN, PERP, SPOT, bar, column_sums, inputs, rules, walk_bars

GRID: Grid = build_grid(rules().views[1], NOW_MS)
LAST = NOW_MS - 5 * MIN


def _net(**bars: tuple[MktBar1m, ...]) -> NetFlow:
    keyed = {PERP: bars.get("perp", ()), SPOT: bars.get("spot", ())}
    source = inputs(bars={k: v for k, v in keyed.items() if v})
    series = [load_series(source, key) for key in (PERP, SPOT)]
    return build_net(align_flows(series, max_lag_ms=10 * MIN), GRID, 4, min_cover_pct=90.0)


def _slot(ohlc: tuple[float, float, float, float], net: float | None) -> tuple[MktBar1m, ...]:
    flat = (ohlc[3],) * 4
    return (
        bar(LAST, ohlc, net=net),
        *(bar(LAST + i * MIN, flat, net=0.0 if net is not None else None) for i in range(1, 5)),
    )


def test_net_is_spread_evenly_over_the_covered_bins() -> None:
    flow = _net(perp=_slot((97_000.0, 97_410.0, 96_990.0, 97_100.0), -6.0))
    assert {(c[0], c[1]): c[2] for c in flow.cells} == {
        (47, 96_800.0): -1.5,
        (47, 97_000.0): -1.5,
        (47, 97_200.0): -1.5,
        (47, 97_400.0): -1.5,
    }
    assert flow.cvd[47] == -6.0
    assert flow.venues_used == (PERP,)


def test_series_add_up_and_columns_match_the_lane() -> None:
    perp, spot = walk_bars(300), walk_bars(300, market="spot", seed=5)
    flow = _net(perp=perp, spot=spot)
    assert flow.venues_used == (PERP, SPOT)
    sums = column_sums(flow.cells, lambda c: c[2])
    sizes = column_sums(flow.cells, lambda c: abs(c[2]))
    for col, value in enumerate(flow.cvd):
        left = GRID.start_ms + col * GRID.col_ms
        exact = sum(b.net_base or 0 for b in (*perp, *spot) if left <= b.open_ms < left + 5 * MIN)
        assert value == pytest.approx(exact, rel=5e-4)
        assert sums[col] == pytest.approx(exact, abs=5e-4 * sizes[col])


def test_bars_without_flow_are_skipped_and_empty_columns_are_null() -> None:
    flow = _net(perp=_slot((97_000.0, 97_010.0, 97_000.0, 97_005.0), None))
    assert flow.cvd == (None,) * 48
    assert flow.cells == ()
    assert flow.venues_used == ()


def test_offsetting_flow_is_zero_not_noise() -> None:
    flat = (97_050.0,) * 4
    nets = (0.1, 0.2, -0.3, 0.0, 0.0)
    flow = _net(perp=tuple(bar(LAST + i * MIN, flat, net=n) for i, n in enumerate(nets)))
    assert flow.cvd[47] == 0.0
    assert flow.cells == ()


def test_a_slightly_late_series_holds_back_the_last_column() -> None:
    """现货晚到一分钟：最后一列等它，不拿只有永续的净量冒充两者之和。"""
    perp, spot = walk_bars(300), walk_bars(300, market="spot", seed=5)
    late, full = _net(perp=perp, spot=spot[:-1]), _net(perp=perp, spot=spot)
    assert late.cvd[47] is None
    assert late.cvd[:47] == full.cvd[:47]
    assert late.venues_used == (PERP, SPOT)
    assert max(cell[0] for cell in late.cells) == 46


def test_a_stopped_series_is_dropped_from_every_column() -> None:
    """现货停更 3 小时：整条剔除并从来源里去掉，不许一部分列是合计、一部分列只有永续。"""
    perp, spot = walk_bars(300), walk_bars(300, market="spot", seed=5)
    assert _net(perp=perp, spot=spot[:-180]) == _net(perp=perp)


def test_flow_that_stops_while_bars_go_on_counts_as_stopped() -> None:
    perp, spot = walk_bars(300), walk_bars(300, market="spot", seed=5)
    blind = tuple(replace(b, buy_base=None, sell_base=None) for b in spot[-60:])
    assert _net(perp=perp, spot=(*spot[:-60], *blind)) == _net(perp=perp)


def test_a_hole_in_one_series_empties_that_column_only() -> None:
    perp, spot = walk_bars(300), walk_bars(300, market="spot", seed=5)
    hole = NOW_MS - 48 * MIN  # 第 38 列里的一分钟
    holed, full = (
        _net(perp=perp, spot=tuple(b for b in spot if b.open_ms != hole)),
        _net(perp=perp, spot=spot),
    )
    assert holed.cvd[38] is None
    assert [c for c in holed.cells if c[0] == 38] == []
    assert (*holed.cvd[:38], *holed.cvd[39:]) == (*full.cvd[:38], *full.cvd[39:])


def test_all_series_stopped_together_keep_what_was_complete() -> None:
    perp, spot = walk_bars(300)[:-60], walk_bars(300, market="spot", seed=5)[:-60]
    flow = _net(perp=perp, spot=spot)
    assert flow.venues_used == (PERP, SPOT)
    assert [col for col, value in enumerate(flow.cvd) if value is None] == list(range(36, 48))
