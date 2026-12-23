"""状态机：十二个状态逐一触发、优先级、缓冲、终态、只在 1H 收盘迁移。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from chain.calc.cex import BatchState, step_batches, venue_batches
from chain.calc.cex._status import classify, cleared_reason, position_of
from chain.calc.cex.types import Batch, Reduction
from contract import BATCH_STATUSES, BatchStatus

from .helpers import HOUR, OI, RULES, START_MS, WARMUP, hour, only, opened, run

# 批次成本区 96,900–97,100，ATR ≈ 400：缓冲 = max(20, 60) = 60。
AGAINST, INSIDE, FAVOR = 96_700.0, 97_000.0, 97_300.0


def _close_long(offset: int, amount: float, close: float) -> BatchState:
    """在 `opened()` 之后第 `offset` 个小时平多 `amount`，收在 `close`。"""
    return step_batches(
        opened(), (hour(WARMUP + offset, -amount, close=close, move=-50, cvd=-100),), RULES
    )


def test_new_batch_is_fresh_then_contested() -> None:
    state = opened()
    assert only(state).status == "fresh"
    after = step_batches(state, (hour(WARMUP + 1),), RULES)
    batch = only(after)
    assert (batch.status, batch.status_since_ms) == ("contested", START_MS + (WARMUP + 2) * HOUR)
    again = only(step_batches(after, (hour(WARMUP + 2),), RULES))
    assert again.status_since_ms == batch.status_since_ms  # 状态没变，起点不动


@pytest.mark.parametrize(
    ("close", "expected"),
    [(AGAINST, "underwater_holding"), (FAVOR, "in_profit_holding"),
     (97_159.0, "contested"), (96_841.0, "contested")],
)  # fmt: skip
def test_position_buffer(close: float, expected: str) -> None:
    assert only(step_batches(opened(), (hour(WARMUP + 1, close=close),), RULES)).status == expected


@pytest.mark.parametrize(
    ("amount", "close", "expected"),
    [
        (299.0, AGAINST, "underwater_holding"),
        (301.0, AGAINST, "stopping_out"),
        (199.0, FAVOR, "in_profit_holding"),
        (201.0, FAVOR, "taking_profit"),
        (500.0, INSIDE, "contested"),
    ],
)
def test_recent_reduction_decides_active_states(amount: float, close: float, expected: str) -> None:
    assert only(_close_long(1, amount, close)).status == expected


def test_reduction_outside_the_window_becomes_reducing_or_reduced() -> None:
    for close, active, after in (
        (AGAINST, "stopping_out", "underwater_reducing"),
        (FAVOR, "taking_profit", "in_profit_reduced"),
    ):
        states = run(_close_long(1, 400, close), [hour(WARMUP + i, close=close) for i in (2, 3, 4)])
        assert [only(s).status for s in states] == [active, active, after]


def test_back_to_cost_after_underwater() -> None:
    state = step_batches(opened(), (hour(WARMUP + 1, close=AGAINST),), RULES)
    states = run(state, [hour(WARMUP + 2, close=INSIDE), hour(WARMUP + 3, close=INSIDE)])
    assert [only(s).status for s in states] == ["back_to_cost", "contested"]


def test_short_batches_mirror_the_directions() -> None:
    state = opened("short")
    assert only(state).side == "short"
    up = step_batches(state, (hour(WARMUP + 1, close=FAVOR),), RULES)
    down = step_batches(state, (hour(WARMUP + 1, close=AGAINST),), RULES)
    assert (only(up).status, only(down).status) == ("underwater_holding", "in_profit_holding")
    squeezed = hour(WARMUP + 1, -950, close=FAVOR, move=50, cvd=100)
    batch = only(step_batches(state, (squeezed,), RULES))
    assert (batch.status, batch.cleared_reason) == ("cleared", "stop")


@pytest.mark.parametrize(
    ("close", "reason"), [(AGAINST, "stop"), (FAVOR, "profit"), (INSIDE, "flat")]
)
def test_cleared_is_terminal_with_a_reason(close: float, reason: str) -> None:
    state = _close_long(1, 900, close)
    batch = only(state)
    assert (batch.status, batch.cleared_reason) == ("cleared", reason)
    # 终态不再变化，也不再被冲减；展示 24 小时后清走。
    states = run(
        state, [hour(WARMUP + 2 + i, -100, close=FAVOR, move=-50, cvd=-9) for i in range(24)]
    )
    assert all(only(s) == batch for s in states[:-1])
    assert states[-1].batches == ()


def test_mixed_reductions_without_majority_are_flat() -> None:
    base = only(opened())
    reductions = (Reduction(1, 5.0, "against"), Reduction(2, 5.0, "favor"))
    assert cleared_reason(replace(base, reductions=reductions)) == "flat"
    assert cleared_reason(base) == "flat"


def test_unknown_batches_stay_unlabeled_until_cleared() -> None:
    state = opened("unknown")
    assert only(state).status == "unlabeled"
    away = step_batches(state, (hour(WARMUP + 1, close=90_000.0, oi_start=OI + 1_000),), RULES)
    assert only(away).status == "unlabeled"
    gone = step_batches(
        away, (hour(WARMUP + 2, -900, move=-9, cvd=-9, oi_start=OI + 1_000),), RULES
    )
    assert (only(gone).status, only(gone).cleared_reason) == ("cleared", "flat")


def test_batches_expire_after_72_hours_and_are_not_listed() -> None:
    states = run(opened(), [hour(WARMUP + 1 + i) for i in range(96)])
    ages = {
        (s.cursor_ms - START_MS) // HOUR - WARMUP: only(s).status for s in states if s.batches
    }  # fmt: skip
    assert (ages[72], ages[73]) == ("contested", "expired")
    assert max(ages) == 73 + 23
    expired = next(s for s in states if s.batches and only(s).status == "expired")
    view = venue_batches(expired, 97_000.0, hl_cost_bands=None, peers={}, rules=RULES)
    assert view.items == ()


def _expected(batch: Batch, where: str, red: float, age_h: int) -> BatchStatus:
    """规格 6.3 状态表的直译，逐行对照。"""
    r = batch.remaining_base / batch.size_base
    table: tuple[tuple[bool, BatchStatus], ...] = (
        (r <= 0.10, "cleared"),
        (age_h > 72, "expired"),
        (batch.side == "unknown", "unlabeled"),
        (where == "against" and red >= 0.30, "stopping_out"),
        (where == "against" and r >= 0.70, "underwater_holding"),
        (where == "against", "underwater_reducing"),
        (where == "favor" and red >= 0.20, "taking_profit"),
        (where == "favor" and r >= 0.70, "in_profit_holding"),
        (where == "favor", "in_profit_reduced"),
        (batch.status in ("stopping_out", "underwater_holding", "underwater_reducing"),
         "back_to_cost"),
        (age_h < 2, "fresh"),
        (True, "contested"),
    )  # fmt: skip
    return next(status for matched, status in table if matched)


def test_classification_matches_the_table_for_every_combination() -> None:
    base = only(opened())
    seen = set()
    for side in ("long", "unknown"):
        for previous in BATCH_STATUSES:
            for retained in (0.05, 0.10, 0.5, 0.70, 1.0):
                for where in ("favor", "against", "inside"):
                    for red in (0.0, 0.20, 0.30):
                        for age_h in (1, 2, 72, 73):
                            batch = replace(
                                base, side=side, status=previous, remaining_base=1_000 * retained
                            )
                            close_ms = batch.first_ms + age_h * HOUR
                            status = classify(
                                batch, close_ms=close_ms, where=where, red=red, rules=RULES
                            )
                            assert status == _expected(batch, where, red, age_h)
                            seen.add(status)
    assert seen == set(BATCH_STATUSES)


def test_wide_zone_uses_the_width_buffer() -> None:
    base = only(opened())
    wide = replace(base, cost=replace(base.cost, lo=90_000.0, hi=100_000.0))  # 缓冲 = 1,000
    assert position_of(wide, 100_999.0, 400.0, RULES) == "inside"
    assert position_of(wide, 101_001.0, 400.0, RULES) == "favor"
    assert position_of(wide, 88_999.0, None, RULES) == "against"


def test_price_between_closes_never_moves_the_state() -> None:
    """现价只影响 `pnl_pct`；状态与它的起点只随 1H 收盘推进。"""
    state = opened()
    views = [
        venue_batches(state, price, hl_cost_bands=None, peers={}, rules=RULES)
        for price in (50_000.0, 97_000.0, 150_000.0)
    ]
    assert {v.items[0].status for v in views} == {"fresh"}
    assert len({v.items[0].pnl_pct for v in views}) == 3
