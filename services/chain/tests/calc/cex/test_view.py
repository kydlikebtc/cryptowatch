"""对外批次：积累中、展示条数、盈亏、在场 lot 汇总、跨所同向、与 HL 成本带的共振。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from chain.calc.cex import BatchState, initial_batch_state, step_batches, venue_batches
from chain.calc.cex.types import Batch
from chain.domain import CexVenue
from contract import CostBand, VenueBatches

from .helpers import (
    HOUR,
    RULES,
    START_MS,
    WARMUP,
    hour,
    only,
    opened,
    run,
    warm_hours,
    warm_state,
    zone,
)

PRICE = 97_970.0


def _view(
    state: BatchState,
    price: float | None = PRICE,
    bands: tuple[CostBand, ...] | None = None,
    peers: dict[CexVenue, BatchState] | None = None,
) -> VenueBatches:
    return venue_batches(state, price, hl_cost_bands=bands, peers=peers or {}, rules=RULES)


def _band(lo: float, long_m: float, short_m: float = 0.0) -> CostBand:
    return CostBand(
        lo=lo, hi=lo + 1_000, long_usd_m=long_m, short_usd_m=short_m, n=1, state_code="mixed",
        state_label="混合", cohort_remain_pct=None, add_1h_usd_m=None, sub_1h_usd_m=None,
    )  # fmt: skip


def test_warming_until_enough_valid_hours() -> None:
    state = step_batches(initial_batch_state("okx", RULES), warm_hours(359, venue="okx"), RULES)
    view = _view(state)
    assert (view.state, view.valid_hours, view.baseline_btc) == ("warming", 359, None)
    assert (view.items, view.lots) == ((), None)
    ready = _view(step_batches(state, (hour(359, 1.0, venue="okx"),), RULES))
    assert (ready.state, ready.valid_hours, ready.baseline_btc) == ("ok", 360, 500.005)
    assert ready.lots is not None
    assert (ready.lots.long_btc, ready.lots.long_in_profit_pct) == (0.0, None)


def test_item_fields() -> None:
    state = opened()
    item = _view(state).items[0]
    first_ms = START_MS + WARMUP * HOUR
    assert item.id == f"binance:long:{first_ms}"
    assert (item.size_btc, item.size_usd_m, item.hours) == (1_000.0, 97.0, 1)
    assert (item.cost_lo, item.cost_mid, item.cost_hi) == (96_900.0, 97_000.0, 97_100.0)
    assert (item.retained_pct, item.retained_method) == (100.0, "lots")
    assert item.pnl_pct == pytest.approx(1.0)
    assert (item.status, item.status_label) == ("fresh", "新批次")
    assert (item.cross_venue, item.hl_resonance) == (False, None)
    assert _view(opened("short")).items[0].pnl_pct == pytest.approx(-1.0)
    assert _view(state, None).items[0].pnl_pct is None
    assert _view(opened("unknown")).items[0].pnl_pct is None


def test_items_are_the_largest_six() -> None:
    base = only(opened())
    batches = tuple(
        replace(base, first_ms=base.first_ms + i * HOUR, size_base=100.0 * (i + 1),
                remaining_base=100.0)
        for i in range(8)
    )  # fmt: skip
    view = _view(replace(opened(), batches=batches))
    assert [item.size_btc for item in view.items] == [800, 700, 600, 500, 400, 300]


def test_lots_summary_counts_by_quantity() -> None:
    lot = opened().lots[0]
    lots = (
        replace(lot, remaining_base=300.0, cost_mid=97_000.0),
        replace(lot, remaining_base=100.0, cost_mid=99_000.0),
        replace(lot, side="short", remaining_base=50.0, cost_mid=99_000.0),
        replace(lot, side="short", remaining_base=150.0, cost_mid=97_000.0),
    )
    summary = _view(replace(opened(), lots=lots)).lots
    assert summary is not None
    assert (summary.long_btc, summary.long_in_profit_pct) == (400.0, 75.0)
    assert (summary.short_btc, summary.short_in_profit_pct) == (200.0, 25.0)
    assert summary.window_h == 72.0
    no_price = _view(replace(opened(), lots=lots), None).lots
    assert no_price is not None
    assert (no_price.long_btc, no_price.long_in_profit_pct) == (400.0, None)


def _peer(offset: int, *, move: float = 100.0) -> BatchState:
    big = hour(WARMUP + offset, 1_000, move=move, cvd=2 * move, venue="bybit")
    return step_batches(warm_state(venue="bybit"), (big,), RULES)


@pytest.mark.parametrize(
    ("offset", "move", "expected"), [(0, 100.0, True), (0, -100.0, False), (1, 100.0, False)]
)
def test_cross_venue_needs_the_same_hour_and_side(offset: int, move: float, expected: bool) -> None:
    item = _view(opened(), peers={"bybit": _peer(offset, move=move)}).items[0]
    assert item.cross_venue is expected


def test_cross_venue_ignores_itself_and_survives_the_peer_being_cleared() -> None:
    state = opened()
    assert not _view(state, peers={"binance": state}).items[0].cross_venue
    assert not _view(opened("unknown"), peers={"bybit": _peer(0)}).items[0].cross_venue
    closing = hour(WARMUP + 1, -5_000, move=-50, cvd=-9, venue="bybit")
    later = [hour(WARMUP + 2 + i, venue="bybit") for i in range(30)]
    peer = run(_peer(0), [closing, *later])[-1]
    assert peer.batches == ()
    assert _view(state, peers={"bybit": peer}).items[0].cross_venue


def _with_cost(lo: float, hi: float, side: str = "long") -> BatchState:
    state = opened(side)
    batch: Batch = replace(only(state), cost=replace(zone(97_000.0), lo=lo, hi=hi))
    return replace(state, batches=(batch,))


def test_resonance_with_the_heaviest_same_side_bands() -> None:
    bands = (_band(97_000, 10.0, 0.0), _band(96_000, 0.0, 10.0))
    for lo, hi, side, expected in (
        (96_500.0, 97_500.0, "long", True),  # 恰好一半落在 97,000 带里
        (96_490.0, 97_500.0, "long", False),
        (96_500.0, 97_500.0, "short", True),
        (96_800.0, 97_800.0, "short", False),
        (97_200.0, 97_200.0, "long", True),  # 零宽成本区看是否落在带内
        (96_200.0, 96_200.0, "long", False),
    ):
        item = _view(_with_cost(lo, hi, side), bands=bands).items[0]
        assert item.hl_resonance is expected
    assert _view(opened("unknown"), bands=bands).items[0].hl_resonance is None
    assert _view(opened(), bands=()).items[0].hl_resonance is False


def test_only_the_top_bands_count_for_resonance() -> None:
    heavy = tuple(_band(100_000.0 + i * 1_000, 100.0 + i) for i in range(5))
    weak = _band(97_000, 1.0)
    state = _with_cost(97_100.0, 97_300.0)
    assert _view(state, bands=(*heavy, weak)).items[0].hl_resonance is False
    assert _view(state, bands=(*heavy[1:], weak)).items[0].hl_resonance is True
