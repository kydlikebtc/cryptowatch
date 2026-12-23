"""calc/range：动态箱体的成立 / 延续 / 破位与宽度边界（手工构造的 K 线）。"""

from __future__ import annotations

import dataclasses

import pytest

from market.calc import range as range_calc
from market.calc.states import NO_CURSOR, AtrState, Box, RangeState
from market.calc.types_p2 import RangeCtx
from market.domain_p2 import BarAgg

from .box_helpers import (
    ATR,
    BOX_HIGH,
    BOX_LOW,
    FIRST_BOX,
    FORMED_AT,
    H,
    box_bars,
    close_ms,
    closed_box,
    mk,
    open_ms,
    reference_atr,
    seq,
    warm_range_state,
    with_range_tf,
    with_section,
)
from .range_helpers import NEXT, RULES, formed, run


# ---------------------------------------------------------------- 初始状态
def test_init_state_is_empty() -> None:
    state = range_calc.init_state("1h", RULES)
    assert state == RangeState("1h", NO_CURSOR, AtrState(RULES.atr_period))
    assert state.active is None
    assert state.closed == ()
    assert state.last_close is None


def test_no_bars_gives_an_empty_view() -> None:
    init = range_calc.init_state("4h", RULES)
    state, info = range_calc.step(init, [], RangeCtx(5, None), RULES)
    assert state is init
    assert info.in_range is False
    assert info.prev_range is None
    assert info.wait_h is None
    assert info.duration_stats.n == 0
    assert info.duration_stats.median_h is None
    assert info.breakout is None


# ---------------------------------------------------------------- 成立
def test_box_forms_on_the_sixth_bar() -> None:
    bars = box_bars()
    early, info = run(bars[:5])
    assert early.active is None
    assert info.in_range is False
    state, info = run(bars, price=10_150.0)
    assert state.active == Box(open_ms(FIRST_BOX), close_ms(FORMED_AT), BOX_HIGH, BOX_LOW, ATR)
    assert state.cursor_ms == bars[-1].open_ms
    assert state.last_close == 10_150.0
    assert state.atr.value == pytest.approx(ATR)
    assert info.in_range is True
    assert info.start_ms == open_ms(FIRST_BOX)
    assert info.age_h == 24.0
    assert info.wait_h is None
    assert (info.high, info.low, info.mid) == (BOX_HIGH, BOX_LOW, 10_100.0)
    assert info.width_usd == 200.0
    assert info.width_atr == 2.0
    assert info.pos_range_pct == 75.0
    assert (info.poc, info.vah, info.val, info.dev_state, info.breakout) == (None,) * 5


def test_no_box_without_atr() -> None:
    # 从零开始：前 14 根没有 ATR，第 15 根（下标 14）才第一次有值，箱体最早在那一根成立
    flat = [(10_000.0, 10_100.0), (10_100.0, 10_100.0)] * 8
    bars = seq(0, flat)
    init = range_calc.init_state("4h", RULES)
    before, _ = range_calc.step(init, bars[:14], RangeCtx(bars[13].close_ms, None), RULES)
    assert before.atr.value is None
    assert before.active is None
    state, _ = range_calc.step(init, bars[:15], RangeCtx(bars[14].close_ms, None), RULES)
    assert state.active == Box(open_ms(9), close_ms(14), BOX_HIGH, BOX_LOW, ATR)
    assert state.atr.value == reference_atr(bars[:15])


def test_age_follows_the_clock_and_position_follows_price() -> None:
    bars = box_bars()
    _, info = run(bars, price=10_300.0, now_ms=bars[-1].close_ms + 90 * 60_000)
    assert info.age_h == 25.5
    assert info.pos_range_pct == 150.0
    assert info.dev_state == "outside_high"
    _, low = run(bars, price=9_900.0)
    assert low.pos_range_pct == -50.0
    assert low.dev_state == "outside_low"
    _, edge = run(bars, price=BOX_HIGH)
    assert edge.dev_state is None  # 踩在边沿上仍算箱内，细分留给 attach_profile


# ---------------------------------------------------------------- 宽度边界
@pytest.mark.parametrize(
    ("top_high", "forms"),
    [(10_350.0, True), (10_351.0, False)],  # 箱宽 350 = 3.5 × ATR 成立；多 1 美元就不成立
)
def test_max_width_boundary(top_high: float, forms: bool) -> None:
    rows = [
        (10_000.0, 10_100.0), (10_100.0, 10_200.0), (10_200.0, 10_250.0),
        (10_250.0, 10_250.0), (10_150.0, 10_150.0), (10_050.0, 10_100.0),
    ]  # fmt: skip
    bars = seq(FIRST_BOX, rows)
    bars[3] = mk(FIRST_BOX + 3, 10_250.0, 10_250.0, high=top_high)
    state, _ = run(bars)
    assert (state.active is not None) is forms
    if state.active is not None:
        assert state.active.width == 350.0
        assert state.active.width == RULES.range.timeframes["4h"].max_width_atr * ATR


@pytest.mark.parametrize(("min_width_atr", "forms"), [(2.0, True), (2.01, False)])
def test_min_width_boundary(min_width_atr: float, forms: bool) -> None:
    rules = with_range_tf(RULES, "4h", min_width_atr=min_width_atr)
    bars = box_bars()  # 箱宽 200 = 2.0 × ATR
    state, _ = range_calc.step(
        warm_range_state(10_050.0), bars, RangeCtx(bars[-1].close_ms, None), rules
    )
    assert (state.active is not None) is forms


def test_too_wide_window_slides_until_it_fits() -> None:
    # 先两根在 10,400–10,600 的高位，再回落到 10,000–10,200 横盘：前两根滑出窗口后才成立
    slide = [(10_500.0, 10_500.0), (10_400.0, 10_400.0), (10_300.0, 10_300.0),
             (10_200.0, 10_200.0), (10_100.0, 10_100.0)]  # fmt: skip
    rows = [*slide, *[(10_000.0, 10_100.0), (10_100.0, 10_100.0)] * 3]
    bars = seq(FIRST_BOX, rows)
    state, _ = run(bars, state=warm_range_state(10_550.0))
    box = state.active
    assert box is not None
    assert box.start_ms > bars[0].open_ms
    assert box.width <= 3.5 * box.atr


def test_window_with_a_gap_does_not_form() -> None:
    bars = box_bars()
    shifted = [*bars[:3], *[dataclasses.replace(b, open_ms=b.open_ms + 4 * H) for b in bars[3:]]]
    state, _ = run(shifted)
    assert state.active is None
    # 缺口之后再凑满连续六根才成立
    more = seq(FORMED_AT + 2, [(10_000.0, 10_100.0), (10_100.0, 10_100.0), (10_000.0, 10_100.0)])
    state, _ = run([*shifted, *more])
    assert state.active is not None
    assert state.active.start_ms == shifted[3].open_ms


def test_close_outside_own_range_is_not_a_candidate() -> None:
    bars = box_bars()
    bars[2] = dataclasses.replace(bars[2], close=10_260.0)  # 坏数据：收盘高于最高价
    state, _ = run(bars)
    assert state.active is None


# ---------------------------------------------------------------- 延续
def test_closes_inside_tolerance_extend_the_box() -> None:
    state, bars = formed()
    more = [
        mk(NEXT, 10_150.0, 10_250.0),  # 收在上确认位（上沿 + 50）上：还不算破位
        mk(NEXT + 1, 9_950.0, 9_950.0, high=10_250.0),  # 收在下确认位上
    ]
    after, info = run([*bars, *more], state=state)
    assert after.active == state.active
    assert after.closed == ()
    assert info.in_range is True
    assert info.age_h == 32.0


def test_wick_through_the_edge_does_not_move_it() -> None:
    state, bars = formed()
    spike = mk(NEXT, 9_700.0, 10_120.0, high=10_900.0)  # 上下影线都远超确认位，收盘在箱内
    after, info = run([*bars, spike], state=state)
    assert after.active == state.active
    assert (info.high, info.low) == (BOX_HIGH, BOX_LOW)
    assert info.width_atr == 2.0  # 成立时的 ATR，不随之后的波动变化
    assert after.atr.value is not None
    assert after.atr.value > ATR


# ---------------------------------------------------------------- 破位
@pytest.mark.parametrize(
    ("low", "close", "exit_dir"),
    [(10_200.0, 10_250.5, 1), (9_949.5, 9_949.5, -1)],
)
def test_close_beyond_confirm_level_ends_the_box(low: float, close: float, exit_dir: int) -> None:
    state, bars = formed()
    breaker = mk(NEXT, low, close, vol=777.0)
    after, info = run([*bars, breaker], state=state, now_ms=breaker.close_ms + 2 * H)
    assert after.active is None
    (box,) = after.closed
    assert (box.start_ms, box.formed_ms) == (open_ms(FIRST_BOX), close_ms(FORMED_AT))
    assert (box.high, box.low, box.atr) == (BOX_HIGH, BOX_LOW, ATR)
    assert box.exit_dir == exit_dir
    assert (box.end_ms, box.break_open_ms) == (breaker.close_ms, breaker.open_ms)
    assert (box.break_close, box.break_vol) == (close, 777.0)
    assert box.duration_h == 28.0
    assert info.in_range is False
    assert info.wait_h == 2.0
    assert (info.start_ms, info.age_h, info.high, info.low, info.mid) == (None,) * 5
    assert (info.width_usd, info.width_atr, info.pos_range_pct, info.dev_state) == (None,) * 4
    prev = info.prev_range
    assert prev is not None
    assert (prev.start_ms, prev.end_ms, prev.exit_dir) == (box.start_ms, box.end_ms, exit_dir)
    assert (prev.high, prev.low, prev.mid, prev.width_usd) == (BOX_HIGH, BOX_LOW, 10_100.0, 200.0)
    assert prev.duration_h == 28.0


def test_next_box_cannot_reuse_bars_of_the_previous_one() -> None:
    state, bars = formed()
    breaker = mk(NEXT, 10_200.0, 10_300.0)
    # 破位后立刻在 10,250–10,450 横盘
    rows = [(10_250.0, 10_350.0), (10_350.0, 10_350.0)] * 3
    after_rows = seq(NEXT + 1, rows)
    all_bars = [*bars, breaker, *after_rows]
    five, _ = run(all_bars[:-1], state=state)
    assert five.active is None  # 破位那根不许进新窗口：还差一根
    six, info = run(all_bars, state=state)
    box = six.active
    assert box is not None
    assert box.start_ms == after_rows[0].open_ms
    assert box.start_ms > six.closed[-1].break_open_ms
    assert (box.high, box.low) == (10_450.0, 10_250.0)
    assert info.in_range is True
    assert info.prev_range is not None  # 有新箱体时仍带着上一个
    assert info.wait_h is None


def test_closed_history_is_capped() -> None:
    rules = with_section(RULES, "range", history_max=2)
    old = (closed_box(-40, 8), closed_box(-30, 9))
    state, bars = formed()
    state = dataclasses.replace(state, closed=old)
    breaker = mk(NEXT, 10_200.0, 10_300.0)
    after, _ = range_calc.step(state, [*bars, breaker], RangeCtx(breaker.close_ms, None), rules)
    assert len(after.closed) == 2
    assert after.closed[0] == old[1]
    assert after.closed[1].end_ms == breaker.close_ms


# ---------------------------------------------------------------- 评审 L-05：单边走势的可选排除
def _one_way_bars() -> list[BarAgg]:
    """六根逐级抬高：宽 300 = 3 × ATR（在 1.0–3.5 之内），净位移 290 ÷ 高低差 300 ≈ 0.97。"""
    rows = [(10_000.0 + 40.0 * i, 10_090.0 + 40.0 * i) for i in range(6)]
    return seq(FIRST_BOX, rows)


@pytest.mark.parametrize(("max_drift_ratio", "forms"), [(None, True), (0.97, True), (0.75, False)])
def test_one_way_window_is_rejected_only_when_the_drift_limit_is_set(
    max_drift_ratio: float | None, forms: bool
) -> None:
    """规格 3.1 的候选条件挡不住单边走势；`max_drift_ratio` 是可选的排除项，默认不设。"""
    rules = with_range_tf(RULES, "4h", max_drift_ratio=max_drift_ratio)
    bars = _one_way_bars()
    state, _ = range_calc.step(
        warm_range_state(10_050.0), bars, RangeCtx(bars[-1].close_ms, None), rules
    )
    assert (state.active is not None) is forms


def test_drift_limit_is_off_in_the_shipped_rule_file() -> None:
    assert all(tf.max_drift_ratio is None for tf in RULES.range.timeframes.values())
