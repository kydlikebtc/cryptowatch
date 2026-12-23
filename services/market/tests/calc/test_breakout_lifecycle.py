"""calc/breakout：跟踪的结束、契约视图（黄金窗口等）、幂等、补多根 = 逐根、无未来函数。"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from market.calc import breakout as breakout_calc
from market.calc import range as range_calc
from market.calc.states import (
    Box,
    BreakoutState,
    BreakoutTrack,
    RangeState,
)
from market.calc.types_p2 import BreakoutCtx, RangeCtx

from .box_helpers import (
    ATR,
    BOX_HIGH,
    BOX_LOW,
    H,
    close_ms,
    closed_box,
    mk,
    open_ms,
    synthetic_series,
    with_section,
)
from .breakout_helpers import (
    RULES,
    UP_BREAKER,
    B,
    broken,
    feed,
    range_state,
    start,
)


# ---------------------------------------------------------------- 结束
def test_new_box_ends_the_track_after_updating_it() -> None:
    box = broken(1)
    state, _, seen = start(UP_BREAKER, box)
    new_box = Box(open_ms(B + 1), close_ms(B + 6), 10_500.0, 10_250.0, ATR)
    quiet = [mk(B + i, 10_240.0, 10_300.0) for i in range(1, 6)]  # 最高 10,340，没到 TP1
    mid, view = feed(state, seen, quiet, box, active=new_box)
    assert mid.active is not None
    assert view is not None
    last = mk(B + 6, 10_300.0, 10_340.0, high=10_360.0)  # 这一根顺手摸到 TP1
    after, view = feed(mid, seen, [last], box, active=new_box)
    assert after.active is None
    assert view is None
    (past,) = after.past
    assert past.ended_ms == close_ms(B + 6)
    assert past.tp1_hit_ms == close_ms(B + 6)
    assert past.extreme_px == 10_360.0


def test_track_ends_when_the_window_is_over() -> None:
    box = broken(1)
    state, _, seen = start(UP_BREAKER, box)
    bars = [mk(B + i, 10_260.0, 10_300.0) for i in range(1, 13)]
    mid, view = feed(state, seen, bars[:11], box)  # 破位后 44 小时
    assert mid.active is not None
    assert view is not None
    assert view.age_h == 44.0
    after, view = feed(mid, seen, bars[11:], box)  # 第 48 小时收盘：跟踪期满
    assert after.active is None
    assert view is None
    assert after.past[-1].ended_ms == close_ms(B + 12)
    assert after.past[-1].brk_ms == close_ms(B)


def test_bar_after_a_gap_past_the_window_only_ends_the_track() -> None:
    box = broken(1)
    state, _, seen = start(UP_BREAKER, box)
    late = mk(B + 30, 10_800.0, 10_900.0, high=11_000.0)  # 中间缺了一大段
    after, view = feed(state, seen, [late], box)
    assert view is None
    (past,) = after.past
    assert past.ended_ms == late.close_ms
    assert (past.extreme_px, past.tp1_hit_ms) == (10_300.0, None)  # 窗口外的 K 线不计入


def test_a_new_break_closes_the_previous_track_first() -> None:
    box = broken(1)
    state, _, seen = start(UP_BREAKER, box)
    second = closed_box(B - 4, 6, high=10_500.0, low=10_300.0, exit_dir=-1)  # 在 B + 1 被破
    breaker = mk(B + 1, 10_200.0, 10_200.0)
    seen.append(breaker)
    ctx = BreakoutCtx(breaker.close_ms, range_state(B + 1, box, second))
    after, view = breakout_calc.step(state, seen, ctx, RULES)
    assert [t.ended_ms for t in after.past] == [breaker.close_ms]
    assert after.active is not None
    assert (after.active.dir, after.active.box_start_ms) == (-1, second.start_ms)
    assert view is not None
    assert view.dir == -1


def test_past_tracks_are_capped() -> None:
    rules = with_section(RULES, "breakout", history_max=2)
    old = tuple(
        BreakoutTrack(
            "4h",
            open_ms(i),
            2.0,
            1.0,
            1,
            2.25,
            2.75,
            3.15,
            close_ms(i),
            2.5,
            None,
            None,
            2.5,
            ended_ms=close_ms(i + 1),
        )
        for i in (10, 20)
    )
    state, _, seen = start(UP_BREAKER, broken(1))
    state = dataclasses.replace(state, past=old)
    late = mk(B + 30, 10_800.0, 10_900.0)
    seen.append(late)
    ctx = BreakoutCtx(late.close_ms, range_state(B + 30, broken(1)))
    after, _ = breakout_calc.step(state, seen, ctx, rules)
    assert len(after.past) == 2
    assert after.past[0] == old[1]
    assert after.past[1].brk_ms == close_ms(B)


# ---------------------------------------------------------------- 视图
def _track(**changes: Any) -> BreakoutTrack:
    base = BreakoutTrack(
        "4h", open_ms(0), BOX_HIGH, BOX_LOW, 1, 10_250.0, 10_350.0, 10_430.0, close_ms(B),
        10_300.0, 1.2, "thin", 10_300.0,
    )  # fmt: skip
    return dataclasses.replace(base, **changes)


@pytest.mark.parametrize(
    ("offset_ms", "golden"),
    [(8 * H - 1, False), (8 * H, True), (16 * H, True), (24 * H, True), (24 * H + 1, False)],
)
def test_golden_window_boundaries(offset_ms: int, golden: bool) -> None:
    view = breakout_calc.to_contract(_track(), close_ms(B) + offset_ms, RULES)
    assert view.in_golden_window is golden
    assert view.age_h == pytest.approx(offset_ms / H)


def test_to_contract_flags_and_clamps() -> None:
    hit = _track(tp1_hit_ms=1, tp2_hit_ms=2, failed_ms=3, ended_ms=4, extreme_px=10_500.0)
    view = breakout_calc.to_contract(hit, close_ms(B) + 5 * H, RULES)
    assert (view.tp1_hit, view.tp2_hit, view.failed) == (True, True, True)
    assert view.ext_w == 1.5
    assert (view.vol_rel, view.vol_tag) == (1.2, "thin")
    # 不合常理的输入也不许给出负数：时刻早于破位、极值落在被破的边沿以内
    odd = breakout_calc.to_contract(_track(extreme_px=10_100.0), close_ms(B) - H, RULES)
    assert (odd.age_h, odd.ext_w) == (0.0, 0.0)
    down = _track(dir=-1, brk_px=9_950.0, tp1=9_850.0, tp2=9_770.0, extreme_px=9_700.0)
    assert breakout_calc.to_contract(down, close_ms(B), RULES).ext_w == 1.5


def test_no_new_bar_keeps_the_state_and_refreshes_age() -> None:
    box = broken(1)
    state, _, seen = start(UP_BREAKER, box)
    ctx = BreakoutCtx(UP_BREAKER.close_ms + 9 * H, range_state(B, box))
    again, view = breakout_calc.step(state, seen, ctx, RULES)
    assert again is state
    assert view is not None
    assert (view.age_h, view.in_golden_window) == (9.0, True)


def test_step_does_not_mutate_its_inputs() -> None:
    box = broken(1)
    state, _, seen = start(UP_BREAKER, box)
    snapshot = dataclasses.replace(state)
    feed(state, list(seen), [mk(B + 1, 10_260.0, 10_400.0)], box)
    assert state == snapshot


# ---------------------------------------------------------------- 与箱体联动：补多根 = 逐根
SERIES = synthetic_series()


def _bar_by_bar(count: int) -> tuple[RangeState, BreakoutState]:
    rng = range_calc.init_state("4h", RULES)
    brk = breakout_calc.init_state("4h")
    for end in range(1, count + 1):
        seen = SERIES[:end]
        now = seen[-1].close_ms
        rng, _ = range_calc.step(rng, seen, RangeCtx(now, None), RULES)
        brk, _ = breakout_calc.step(brk, seen, BreakoutCtx(now, rng), RULES)
    return rng, brk


def test_synthetic_series_exercises_every_outcome() -> None:
    _, state = _bar_by_bar(len(SERIES))
    tracks = [*state.past, *([state.active] if state.active else [])]
    assert len(tracks) >= 6
    assert any(t.failed_ms is not None for t in tracks)
    assert any(t.tp1_hit_ms is not None for t in tracks)
    assert any(t.tp2_hit_ms is not None for t in tracks)
    assert {t.dir for t in tracks} == {1, -1}
    assert all(t.ended_ms is not None for t in state.past)
    assert [t.brk_ms for t in state.past] == sorted(t.brk_ms for t in state.past)


@pytest.mark.parametrize("split", [1, 57, 133, 200, 268, 333, 419])
def test_catching_up_many_bars_equals_bar_by_bar(split: int) -> None:
    full_range, full = _bar_by_bar(len(SERIES))
    _, head = _bar_by_bar(split)
    ctx = BreakoutCtx(SERIES[-1].close_ms, full_range)
    state, _ = breakout_calc.step(head, SERIES, ctx, RULES)
    assert state == full


def test_truncated_input_never_changes_earlier_tracks() -> None:
    """无未来函数：截断到任意一根，已结束的跟踪就是全量结果里那一刻之前结束的那些。"""
    _, full = _bar_by_bar(len(SERIES))
    for count in range(20, len(SERIES), 7):
        _, state = _bar_by_bar(count)
        cutoff = SERIES[count - 1].close_ms
        assert state.past == tuple(
            t for t in full.past if t.ended_ms is not None and t.ended_ms <= cutoff
        ), count
