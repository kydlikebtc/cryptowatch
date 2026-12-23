"""四象限足迹：判定与主终端 P1 规格 3.2 同一定义。"""

from __future__ import annotations

import pytest

from chain.calc.panorama.grid import build_grid
from chain.calc.panorama.quad import QuadSlot, build_quad, build_slots
from chain.calc.panorama.series import align_flows, load_series
from chain.domain import MktBar1m
from chain.testing import NOW_MS

from .helpers import MIN, PERP, SLOT, SPOT, bar, inputs, rules

GRID = build_grid(rules().views[1], NOW_MS)
LAST = NOW_MS - SLOT


def _bars(move: float, net: float | None, *, market: str = "perp") -> tuple[MktBar1m, ...]:
    """一个 5 分钟桶：从 97,000 走到 97,000 + move，净量平均分到 5 根。"""
    step = move / 5
    out = []
    for i in range(5):
        start, end = 97_000 + step * i, 97_000 + step * (i + 1)
        ohlc = (start, max(start, end), min(start, end), end)
        flow = None if net is None else net / 5
        out.append(bar(LAST + i * MIN, ohlc, net=flow, market=market))
    return tuple(out)


def _slots(
    perp: tuple[MktBar1m, ...], delta: float, spot: tuple[MktBar1m, ...] = ()
) -> tuple[QuadSlot, ...]:
    source = inputs(bars={PERP: perp, SPOT: spot})
    flows = [load_series(source, PERP), load_series(source, SPOT)]
    return build_slots(flows[0], align_flows(flows, max_lag_ms=10 * MIN), {LAST: delta})


@pytest.mark.parametrize(
    ("move", "delta", "net", "kind"),
    [
        (50.0, 30.0, 4.0, "open_long"),
        (-50.0, -30.0, -4.0, "close_long"),
        (-50.0, 30.0, -4.0, "open_short"),
        (50.0, -30.0, 4.0, "close_short"),
        (50.0, 30.0, -4.0, "unknown"),
        (-50.0, 30.0, 4.0, "unknown"),
        (0.0, 30.0, 4.0, "unknown"),
        (50.0, 30.0, None, "unknown"),
    ],
)
def test_direction_follows_price_oi_and_flow(
    move: float, delta: float, net: float | None, kind: str
) -> None:
    (slot,) = _slots(_bars(move, net), delta)
    assert slot.kind == kind
    assert slot.size == 30.0


def test_flow_is_the_sum_of_the_configured_series() -> None:
    (slot,) = _slots(_bars(50.0, 4.0), 30.0, _bars(50.0, -9.0, market="spot"))
    assert slot.kind == "unknown"


def test_bucket_without_every_source_has_no_direction() -> None:
    """现货缺一分钟：只凭永续判方向会与两者合计的方向相反。"""
    spot = _bars(50.0, -9.0, market="spot")
    (slot,) = _slots(_bars(50.0, 4.0), 30.0, spot[:-1])
    assert slot.kind == "unknown"


def test_incomplete_bucket_has_no_direction() -> None:
    (slot,) = _slots(_bars(50.0, 4.0)[:-1], 30.0)
    assert slot.kind == "unknown"


def test_cells_use_the_typical_price_and_report_the_unknown_share() -> None:
    slots = (
        QuadSlot(LAST - 2 * SLOT, 40.0, "open_long", 97_010.0),
        QuadSlot(LAST - SLOT, 25.0, "unknown", 97_010.0),
        QuadSlot(LAST, 10.0, "close_short", 97_399.0),
        QuadSlot(GRID.start_ms - SLOT, 500.0, "open_long", 97_000.0),
        QuadSlot(GRID.end_ms, 500.0, "open_long", 97_000.0),
    )
    layer = build_quad(slots, GRID, 4)
    assert layer is not None
    assert layer.unknown_pct == pytest.approx(33.33)
    assert sorted(layer.cells) == [
        (45, 97_000.0, 40.0, 0.0, 0.0, 0.0),
        (47, 97_200.0, 0.0, 0.0, 0.0, 10.0),
    ]


def test_no_oi_means_no_layer_and_flat_oi_means_no_share() -> None:
    assert build_quad((), GRID, 4) is None
    flat = build_quad((QuadSlot(LAST, 0.0, "unknown", None),), GRID, 4)
    assert flat is not None
    assert flat.unknown_pct is None
    assert flat.cells == ()
