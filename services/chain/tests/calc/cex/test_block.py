"""整块组装与回放统计。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from chain.calc.cex import (
    BatchState,
    CexBlockInputs,
    build_cex_block,
    initial_batch_state,
    replay_venue,
    step_batches,
)
from chain.domain import CexVenue
from chain.testing import NOW_MS, assert_no_full_address, make_ratio_points
from contract import BATCH_STATUSES, CEX_VENUES, TILT_ROWS, canonical_json

from .helpers import HOUR, RULES, START_MS, WARMUP, hour, opened, random_hours, run, warm_hours


def _inputs(
    venues: tuple[CexVenue, ...] = CEX_VENUES,
    states: dict[CexVenue, BatchState] | None = None,
) -> CexBlockInputs:
    ratios = {
        key: make_ratio_points(key[0], key[1], NOW_MS - 2 * HOUR, [0.5, 0.52, 0.55], period="1h")
        for key in TILT_ROWS
    }
    return CexBlockInputs(
        "BTC", NOW_MS, 97_500.0, venues, {"binance": opened()} if states is None else states,
        ratios, (),
    )  # fmt: skip


def test_block_has_fixed_rows_and_states() -> None:
    block = build_cex_block(_inputs(), RULES)
    assert tuple(b.venue for b in block.batches) == CEX_VENUES
    assert [b.state for b in block.batches] == ["ok", "warming", "warming"]
    assert (block.as_of_ms, block.rule_version) == (NOW_MS, RULES.rule_version)
    assert [u.id for u in block.unavailable] == ["cex_account_level"]
    assert block.batches[0].items[0].hl_resonance is False
    assert_no_full_address(block)


def test_disabled_venue_keeps_its_rows_with_a_reason() -> None:
    full = build_cex_block(_inputs(), RULES)
    block = build_cex_block(_inputs(venues=("bybit", "okx")), RULES)
    assert len(block.tilt.rows) == len(full.tilt.rows)
    assert all(
        (row.long_share_pct is None) is (row.venue == "binance") for row in block.tilt.rows
    )  # fmt: skip
    disabled = block.batches[0]
    assert (disabled.state, disabled.items, disabled.lots) == ("disabled", (), None)
    assert [u.id for u in block.unavailable] == ["cex_account_level", "venue_disabled:binance"]
    assert block.unavailable[1].reason == RULES.venue_disabled_reason


def test_disabled_peer_does_not_count_as_cross_venue() -> None:
    peer = step_batches(
        initial_batch_state("bybit", RULES),
        (*warm_hours(venue="bybit"), hour(WARMUP, 1_000, move=100, cvd=200, venue="bybit")),
        RULES,
    )
    states: dict[CexVenue, BatchState] = {"binance": opened(), "bybit": peer}
    enabled = build_cex_block(_inputs(states=states), RULES)
    assert [b.items[0].cross_venue for b in enabled.batches[:2]] == [True, True]
    disabled = build_cex_block(_inputs(("binance", "okx"), states), RULES)
    assert disabled.batches[0].items[0].cross_venue is False


def test_same_input_gives_identical_bytes() -> None:
    state = run(initial_batch_state("binance", RULES), random_hours(500, seed=8))[-1]
    inputs = _inputs(states={"binance": state})
    first = canonical_json(build_cex_block(inputs, RULES))
    assert canonical_json(build_cex_block(inputs, RULES)) == first


def test_replay_statistics_by_hand() -> None:
    hours = [
        *warm_hours(),
        hour(WARMUP, 1_000, move=100, cvd=200),
        hour(WARMUP + 1, -400, move=-50, cvd=-9),
        *[hour(WARMUP + i) for i in range(2, 7)],
        hour(WARMUP + 7, -600, move=-50, cvd=-9),
        *[hour(WARMUP + i) for i in range(8, 90)],
    ]
    result = replay_venue(hours, RULES)
    assert (result.venue, result.hours_n, result.valid_hours_n) == ("binance", 490, 490)
    assert (result.start_ms, result.end_ms) == (START_MS, START_MS + 490 * HOUR)
    assert result.batches_n == 1
    assert result.baseline_base == pytest.approx(500.0)
    assert result.baseline_oi_pct == pytest.approx(0.5)
    # 6 小时时剩 60%；第 8 个小时出清，之后的年龄沿用终值。
    assert [age for age, _ in result.retention] == [6, 24, 72]
    assert [kept for _, kept in result.retention] == pytest.approx([60.0, 0.0, 0.0])
    # 200 个预热增仓小时方向不明，加上 1 个多头批次。
    assert result.unknown_hours_pct == pytest.approx(200 / 201 * 100)
    counts = dict(result.status_hours)
    assert tuple(counts) == BATCH_STATUSES
    assert (counts["fresh"], counts["contested"], counts["cleared"]) == (1, 6, 24)


def test_replay_of_a_short_history_reports_nulls() -> None:
    result = replay_venue([hour(0, None), hour(1, None)], RULES)
    assert (result.baseline_base, result.baseline_oi_pct, result.concurrent_median) == (
        None, None, None,
    )  # fmt: skip
    assert result.unknown_hours_pct is None
    assert result.retention == ((6, None), (24, None), (72, None))


def test_replay_matches_plain_stepping_and_rejects_empty() -> None:
    hours = random_hours(600, seed=9)
    states = run(initial_batch_state("binance", RULES), hours)
    seen = {(b.first_ms, b.side) for s in states for b in s.batches}
    result = replay_venue(hours, RULES)
    assert result.batches_n == len(seen) > 0
    assert replay_venue(hours, RULES) == result
    assert result.concurrent_median is not None
    with pytest.raises(ValueError, match="不能为空"):
        replay_venue([], RULES)


def test_missing_price_and_hl_are_null_not_zero() -> None:
    block = build_cex_block(replace(_inputs(), price=None, hl_cost_bands=None), RULES)
    item = block.batches[0].items[0]
    assert (block.price, item.pnl_pct, item.hl_resonance) == (None, None, None)


# ---------------------------------------------------------------- 断更
def test_stale_venue_reports_no_lots_and_says_so() -> None:
    """批次停在断更之前：在场 lot 是「现在还剩多少」，不能拿几小时前的数充当。"""
    state = opened()
    inputs = replace(_inputs(states={"binance": state}), max_lag_h=1)
    fresh = build_cex_block(replace(inputs, now_ms=state.cursor_ms + HOUR + HOUR // 2), RULES)
    assert fresh.batches[0].lots is not None
    assert not [u.id for u in fresh.unavailable if u.id.startswith("venue_stale")]
    stale = build_cex_block(replace(inputs, now_ms=state.cursor_ms + 2 * HOUR), RULES)
    assert stale.batches[0].state == "ok"
    assert stale.batches[0].items  # 批次照列
    assert stale.batches[0].lots is None
    assert [u.id for u in stale.unavailable][-1] == "venue_stale:binance"
