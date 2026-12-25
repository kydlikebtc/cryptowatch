"""`hl_positions` 块的组装。"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from chain.calc.hl import (
    GroupFlows,
    HlBlockInputs,
    MoverIdentity,
    build_cost_bands,
    build_hl_block,
    initial_moves_state,
    split_fresh,
    step_moves,
    to_smart_events,
)
from chain.domain import (
    HlLiqEventRow,
    HlPositionChange,
    HlTrackedTrade,
    SourceHealth,
    TrackedPosition,
)
from chain.testing import NOW_MS, assert_no_full_address, make_ctx, synthetic_address
from contract import HL_GROUPS, GroupFlow, HlPositionsBlock, SmartEvent

from .support import FRESHNESS, HOUR_MS, PRICE, PROFILE_RULES, RULES, logged, tracked

HEALTH = SourceHealth("hyperliquid.info", True, NOW_MS - 2_000, 412, None)


def _rows(scale: float = 1.0) -> tuple[TrackedPosition, ...]:
    """合计 800 × scale 枚币，两侧都有清算位。"""
    return (
        tracked(1, 300.0 * scale, 95_200.0, 88_100.0, tag="smart"),
        tracked(2, 150.0 * scale, 99_100.0, None, tag="weak", is_whale=True),
        tracked(3, -350.0 * scale, 97_600.0, 104_000.0),
    )


def _liq_row(ago_ms: int, index: int = 7, status: Any = "confirmed") -> HlLiqEventRow:
    return HlLiqEventRow(
        NOW_MS - ago_ms, synthetic_address(index), "BTC", "long", 40.0, 93_700.0, 3_748_000.0,
        status, "market", -132_000.0, 400_000.0,
    )  # fmt: skip


def _smart_events() -> tuple[SmartEvent, ...]:
    address = synthetic_address(1)
    watch = {address: MoverIdentity("smart", False, None)}
    trade = HlTrackedTrade(5, address, "BTC", NOW_MS - 60_000, "buy", "open", 9.0, 97_000.0, 0.0)
    state = step_moves(
        initial_moves_state(PROFILE_RULES), [trade], watch, now_ms=NOW_MS, window_h=72,
        rules=PROFILE_RULES,
    )  # fmt: skip
    return to_smart_events(
        state, watch, now_ms=NOW_MS, window_h=72, max_events=40, rules=PROFILE_RULES
    )


INPUTS = HlBlockInputs(
    symbol="BTC",
    now_ms=NOW_MS,
    ctx=make_ctx(PRICE, oi_base=1_000.0),
    positions=(*_rows(), tracked(4, 10.0, 96_000.0, age_s=500)),
    hot_n=300,
    universe_n=23_874,
    was_ok=False,
    cohorts=(),
    changes=(),
    smart_events=_smart_events(),
    liq_events=(_liq_row(60_000),),
    attributions=("署名",),
    health=(HEALTH,),
    watched_since_ms=NOW_MS - HOUR_MS,
)


def _build(**overrides: Any) -> HlPositionsBlock:
    inputs = dataclasses.replace(INPUTS, **overrides)
    return build_hl_block(inputs, RULES, PROFILE_RULES, FRESHNESS)


def test_ok_block_has_every_part(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    block = _build()
    assert (block.symbol, block.price, block.as_of_ms) == ("BTC", PRICE, NOW_MS)
    assert (block.rule_version, block.profile_rule_version) == (
        RULES.rule_version,
        PROFILE_RULES.rule_version,
    )
    assert (block.coverage.state, block.coverage.pct, block.coverage.stale_n) == ("ok", 80.0, 1)
    assert block.liq_map is not None
    assert block.liq_map.magnet is not None
    assert block.liq_map.magnet.label == "balanced"
    assert block.quadrants is not None
    assert [q.n for q in block.quadrants] == [1, 1, 1, 0]
    assert block.net_upnl_pct is not None
    assert block.cost_bands is not None
    assert [b.lo for b in block.cost_bands] == [99_000, 97_000, 95_000]
    assert block.cost_bands[1].add_1h_usd_m == 0
    assert [t.n for t in block.tags] == [1, 1, 0, 0, 1]
    assert (len(block.smart_events), len(block.liq_events)) == (1, 1)
    assert block.attributions == ("署名",)
    assert block.data_health[0].model_dump() == dataclasses.asdict(HEALTH)
    (ctx,) = logged(caplog, "hl_block_built")
    assert (ctx["state"], ctx["coverage_pct"], ctx["fresh_n"], ctx["stale_n"]) == ("ok", 80.0, 3, 1)
    assert (ctx["band_flow_known"], ctx["watched_since_ms"]) == (True, NOW_MS - HOUR_MS)


@pytest.mark.parametrize("since_ms", [None, NOW_MS - HOUR_MS + 1])
def test_band_flows_are_null_when_part_of_the_hour_was_unwatched(
    caplog: pytest.LogCaptureFixture, since_ms: int | None
) -> None:
    caplog.set_level("INFO")
    bands = _build(watched_since_ms=since_ms).cost_bands
    assert bands is not None
    assert [(b.add_1h_usd_m, b.sub_1h_usd_m) for b in bands] == [(None, None)] * 3
    (ctx,) = logged(caplog, "hl_block_built")
    assert (ctx["band_flow_known"], ctx["watched_since_ms"]) == (False, since_ms)


def test_band_flows_are_unchanged_when_the_hour_was_watched() -> None:
    """一直看着的时候，成本带与只调计算函数逐值相同。"""
    changes = tuple(
        HlPositionChange(
            NOW_MS - ago_ms, synthetic_address(3), "BTC", prev, new, None, None, 97_500.0, None,
            "poll",
        )
        for ago_ms, prev, new in ((HOUR_MS, -300.0, -340.0), (60_000, -360.0, -350.0))
    )  # fmt: skip
    fresh, _stale = split_fresh(INPUTS.positions, NOW_MS, FRESHNESS)
    expected = build_cost_bands(fresh, PRICE, (), changes, now_ms=NOW_MS, rules=RULES)
    assert _build(changes=changes).cost_bands == expected
    assert (expected[1].add_1h_usd_m, expected[1].sub_1h_usd_m) == (3.9, 0.975)


def test_census_hides_the_maps_but_keeps_tags_and_events() -> None:
    block = _build(positions=_rows(0.2))
    assert block.coverage.state == "census"
    gated = (block.liq_map, block.quadrants, block.net_upnl_pct, block.cost_bands)
    assert gated == (None, None, None, None)
    assert block.price == PRICE
    assert block.tags[0].n == 1
    assert (len(block.smart_events), len(block.liq_events)) == (1, 1)


def test_warming_only_hides_the_magnet() -> None:
    block = _build(positions=_rows(0.7))
    assert block.coverage.state == "warming"
    assert block.liq_map is not None
    assert block.liq_map.magnet is None
    assert block.liq_map.bins
    assert None not in (block.quadrants, block.net_upnl_pct, block.cost_bands)


def test_degraded_with_enough_coverage_still_has_a_magnet() -> None:
    stale = tracked(9, 300.0, 96_000.0, age_s=500)
    block = _build(positions=(*_rows(), stale), was_ok=True)
    assert block.coverage.state == "degraded"
    assert block.liq_map is not None
    assert block.liq_map.magnet is not None
    low = _build(positions=(*_rows(0.7), stale), was_ok=True)
    assert low.coverage.state == "degraded"
    assert low.liq_map is not None
    assert low.liq_map.magnet is None


@pytest.mark.parametrize("pct", [29.996, 69.996])
def test_state_and_gates_agree_at_rounding_boundaries(pct: float) -> None:
    # 显示值进位到 30 / 70 时状态也跟着进位，契约的门禁校验不会被触发。
    block = _build(positions=(tracked(1, pct * 10, 95_000.0, 88_000.0),))
    assert block.coverage.pct == round(pct, 2)
    assert block.coverage.state in ("warming", "ok")


def test_without_ctx_the_block_is_a_census_with_null_price() -> None:
    block = _build(ctx=None)
    assert (block.price, block.coverage.state, block.liq_map) == (None, "census", None)
    assert block.tags[0].long_usd_m > 0


def test_liq_events_are_confirmed_recent_sorted_and_capped() -> None:
    rows = tuple(_liq_row(i * 1_000, index=i % 3 + 7) for i in range(30))
    others = (
        _liq_row(500, 20, "suspected"), _liq_row(600, 21, "rejected"),
        _liq_row(72 * HOUR_MS + 1, 22), _liq_row(0, 23),
    )  # fmt: skip
    events = _build(liq_events=(*rows, *others)).liq_events
    assert len(events) == RULES.events.max_liq
    assert [e.ts_ms for e in events[:3]] == [NOW_MS, NOW_MS, NOW_MS - 1_000]
    assert events[0].id < events[1].id
    old = _build(liq_events=(_liq_row(72 * HOUR_MS + 1),)).liq_events
    assert old == ()


def test_no_full_address_anywhere() -> None:
    assert_no_full_address(_build())
    assert_no_full_address(_build(positions=_rows(0.2)))


def test_same_inputs_in_any_order_give_the_same_bytes() -> None:
    once = _build().model_dump_json()
    assert _build().model_dump_json() == once
    assert _build(positions=INPUTS.positions[::-1]).model_dump_json() == once


def test_group_flows_land_on_their_group_and_unknown_stays_null() -> None:
    flows = {tag: GroupFlow(traded_net_btc=float(i), enrolled_net_btc=-1.0, traded_n=i)
             for i, tag in enumerate(HL_GROUPS)}  # fmt: skip
    tags = _build(group_flows=GroupFlows(h1=flows)).tags
    assert [t.flow_1h for t in tags] == [flows[tag] for tag in HL_GROUPS]
    assert [t.flow_24h for t in tags] == [None] * len(HL_GROUPS)
    assert all(t.flow_1h is None for t in _build().tags)
