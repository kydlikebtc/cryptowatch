"""calc/range：持续时间分布、幂等、增量与重建一致、无未来函数、箱内成交量分布的挂接。"""

from __future__ import annotations

import dataclasses
from typing import Literal

import pytest

from contract import RangeInfo, VpLevels
from market.calc import range as range_calc
from market.calc.states import Box, ClosedBox, RangeState
from market.calc.types_p2 import RangeCtx

from .box_helpers import (
    FORMED_AT,
    WARM_BARS,
    H,
    box_bars,
    close_ms,
    closed_box,
    mk,
    seq,
    synthetic_series,
    warm_range_state,
)
from .range_helpers import NEXT, RULES, formed, run


# ---------------------------------------------------------------- 持续时间分布
def _state_with_history(bars_long: tuple[int, ...]) -> RangeState:
    closed = tuple(closed_box(-200 + 20 * i, n) for i, n in enumerate(bars_long))
    return warm_range_state(10_050.0, closed=closed)


def test_duration_stats_from_closed_boxes() -> None:
    start = _state_with_history((7, 9, 10, 12, 20))  # 28 / 36 / 40 / 48 / 80 小时
    _, info = run(box_bars(), state=start, now_ms=close_ms(FORMED_AT) + 16 * H)
    stats = info.duration_stats
    assert (stats.n, stats.cur_h) == (5, 40.0)
    assert (stats.median_h, stats.min_h, stats.max_h) == (40.0, 28.0, 80.0)
    assert stats.mean_h == pytest.approx(46.4)
    assert stats.vs_med_pct == 0.0
    assert stats.verdict == RULES.range.verdicts["typical"]


@pytest.mark.parametrize(
    ("extra_h", "kind"),
    [(5.5, "short"), (6, "typical"), (26, "typical"), (26.5, "long")],  # 箱龄 29.5 / 30 / 50 / 50.5
)
def test_verdict_thresholds(extra_h: float, kind: Literal["short", "typical", "long"]) -> None:
    start = _state_with_history((7, 9, 10, 12, 20))  # 中位数 40h：-25% = 30h，+25% = 50h
    now = close_ms(FORMED_AT) + round(extra_h * H)
    _, info = run(box_bars(), state=start, now_ms=now)
    assert info.duration_stats.verdict == RULES.range.verdicts[kind]


def test_verdict_is_null_below_five_samples() -> None:
    start = _state_with_history((7, 9, 10, 12))
    _, info = run(box_bars(), state=start)
    stats = info.duration_stats
    assert stats.n == 4
    assert stats.median_h == 38.0
    assert stats.vs_med_pct == pytest.approx((24 / 38 - 1) * 100)
    assert stats.verdict is None


def test_stats_without_a_current_box() -> None:
    start = _state_with_history((7, 9, 10, 12, 20))
    _, info = run(box_bars()[:3], state=start)
    stats = info.duration_stats
    assert (stats.n, stats.cur_h, stats.vs_med_pct, stats.verdict) == (5, None, None, None)
    assert stats.median_h == 40.0
    assert info.prev_range is not None
    assert info.wait_h is not None


# ---------------------------------------------------------------- 幂等 / 增量 / 无未来函数
def test_no_new_bar_returns_the_same_state_and_refreshes_the_view() -> None:
    state, bars = formed()
    again, info = run(bars, state=state, price=10_050.0, now_ms=bars[-1].close_ms + 3 * H)
    assert again is state
    assert info.age_h == 27.0
    assert info.pos_range_pct == 25.0


def test_step_does_not_mutate_its_inputs() -> None:
    start = warm_range_state(10_050.0)
    snapshot = dataclasses.replace(start)
    bars = box_bars()
    copy = list(bars)
    run(bars, state=start)
    assert start == snapshot
    assert bars == copy


def test_a_tail_of_min_bars_is_enough() -> None:
    state, bars = formed()
    breaker = mk(NEXT, 10_200.0, 10_300.0)
    rows = seq(NEXT + 1, [(10_250.0, 10_350.0), (10_350.0, 10_350.0)] * 3)
    full = [*bars, breaker, *rows]
    whole, _ = run(full, state=state)
    cut, _ = run(full[:-1], state=state)
    tail, _ = run(full[-6:], state=cut)
    assert tail == whole


SERIES = synthetic_series()


def _rebuild(count: int) -> tuple[RangeState, RangeInfo]:
    bars = SERIES[:count]
    return range_calc.rebuild("4h", bars, RangeCtx(bars[-1].close_ms, bars[-1].close), RULES)


def test_synthetic_series_actually_exercises_boxes() -> None:
    state, _ = _rebuild(len(SERIES))
    assert len(state.closed) >= 6
    assert {box.exit_dir for box in state.closed} == {1, -1}


def test_rebuild_equals_step_from_scratch() -> None:
    ctx = RangeCtx(SERIES[-1].close_ms, 123.0)
    init = range_calc.init_state("4h", RULES)
    assert range_calc.rebuild("4h", SERIES, ctx, RULES) == range_calc.step(init, SERIES, ctx, RULES)


def test_incremental_equals_rebuild_at_every_split() -> None:
    full_state, full_info = _rebuild(len(SERIES))
    ctx = RangeCtx(SERIES[-1].close_ms, SERIES[-1].close)
    for split in range(1, len(SERIES)):
        head, _ = _rebuild(split)
        state, info = range_calc.step(head, SERIES, ctx, RULES)
        assert state == full_state, split
        assert info == full_info, split


def test_bar_by_bar_equals_rebuild() -> None:
    state = range_calc.init_state("4h", RULES)
    for count in range(1, len(SERIES) + 1):
        bars = SERIES[:count]
        state, info = range_calc.step(
            state, bars, RangeCtx(bars[-1].close_ms, bars[-1].close), RULES
        )
        if count % 60 == 0 or count == len(SERIES):
            assert (state, info) == _rebuild(count), count


def test_truncated_input_never_changes_earlier_output() -> None:
    """无未来函数：截到任意一根为止的结果，就是全量结果里那一刻之前的部分。"""
    full_state, _ = _rebuild(len(SERIES))
    boxes: dict[int, Box | ClosedBox] = {box.start_ms: box for box in full_state.closed}
    if full_state.active is not None:
        boxes[full_state.active.start_ms] = full_state.active
    for count in range(1, len(SERIES)):
        state, _ = _rebuild(count)
        cutoff = SERIES[count - 1].close_ms
        assert state.closed == tuple(b for b in full_state.closed if b.end_ms <= cutoff), count
        if state.active is not None:
            later = boxes[state.active.start_ms]
            assert (later.formed_ms, later.high, later.low, later.atr) == (
                state.active.formed_ms, state.active.high, state.active.low, state.active.atr,
            )  # fmt: skip


# ---------------------------------------------------------------- attach_profile
def _levels(val: float, poc: float, vah: float) -> VpLevels:
    return VpLevels(val=val, poc=poc, vah=vah, bin_usd=25.0, volume_btc=1_234.0, va_rel=None)


@pytest.mark.parametrize(
    ("price", "expected"),
    [
        (10_180.0, "above_vah"),
        (10_150.0, "inside"),  # 踩在 VAH 上算价值区内
        (10_100.0, "inside"),
        (10_050.0, "inside"),
        (10_020.0, "below_val"),
        (10_260.0, "outside_high"),
        (9_990.0, "outside_low"),
    ],
)
def test_attach_profile_fills_levels_and_refines_dev_state(price: float, expected: str) -> None:
    _, info = run(box_bars(), price=price)
    out = range_calc.attach_profile(info, _levels(10_050.0, 10_100.0, 10_150.0), price)
    assert (out.poc, out.vah, out.val) == (10_100.0, 10_150.0, 10_050.0)
    assert out.dev_state == expected
    assert info.poc is None  # 入参不变
    assert out.model_copy(update={"poc": None, "vah": None, "val": None, "dev_state": None}) == (
        info.model_copy(update={"dev_state": None})
    )


def test_attach_profile_is_a_no_op_without_inputs() -> None:
    _, boxed = run(box_bars(), price=10_100.0)
    levels = _levels(10_050.0, 10_100.0, 10_150.0)
    assert range_calc.attach_profile(boxed, None, 10_100.0) is boxed
    assert range_calc.attach_profile(boxed, levels, None) is boxed
    _, empty = run(box_bars()[:3], price=10_100.0)
    assert range_calc.attach_profile(empty, levels, 10_100.0) is empty


def test_warm_state_matches_a_real_warm_up() -> None:
    """造数工具自检：15 根真实波幅为 100 的 K 线喂完，ATR 状态与预热状态一致。"""
    rows = [(10_000.0 - 100.0 * i, 10_000.0 - 100.0 * i) for i in range(WARM_BARS)]
    bars = seq(0, rows)
    state, _ = range_calc.rebuild("4h", bars, RangeCtx(bars[-1].close_ms, None), RULES)
    warm = warm_range_state(bars[-1].close)
    assert state.atr == warm.atr
    assert state.cursor_ms == warm.cursor_ms
    assert state.active is None  # 单边下跌：六根跨度 600 > 3.5 × ATR
