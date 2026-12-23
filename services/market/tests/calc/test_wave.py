"""calc/wave：六个阶段的每一次切换与 null 阶段、波段历程、阶段时长、所依据的箱体、助推因子透传。"""

from __future__ import annotations

import dataclasses
from typing import Any, Literal

import pytest

from contract import BOOSTER_IDS, PHASE_CODES, Booster, Breakout, PhaseCode, WaveInfo
from contract.samples import build_range_block
from market.calc import breakout as breakout_calc
from market.calc import wave as wave_calc
from market.calc.states import (
    NO_CURSOR,
    Box,
    BreakoutState,
    BreakoutTrack,
    ClosedBox,
    WaveSeg,
    WaveState,
)
from market.calc.types_p2 import WaveCtx
from market.rules.p2 import load_structure_rules

from .box_helpers import (
    ATR,
    BOX_HIGH,
    BOX_LOW,
    H,
    close_ms,
    closed_box,
    mk,
    open_ms,
    warm_range_state,
    with_section,
)

RULES = load_structure_rules()
BOOSTERS = build_range_block().wave.boosters
FIVE = tuple(closed_box(-200 + 20 * i, n) for i, n in enumerate((7, 9, 10, 12, 20)))
"""五个历史箱体：28 / 36 / 40 / 48 / 80 小时，中位数 40 小时。"""
BOX = Box(open_ms(0), close_ms(5), BOX_HIGH, BOX_LOW, ATR)
BRK = 10  # 破位那根的下标


def track(dir_: Literal[1, -1] = 1, **changes: Any) -> BreakoutTrack:
    """下标 BRK 那根收盘时确认的破位。"""
    up = dir_ == 1
    base = BreakoutTrack(
        "4h", open_ms(0), BOX_HIGH, BOX_LOW, dir_, 10_250.0 if up else 9_950.0,
        10_350.0 if up else 9_850.0, 10_430.0 if up else 9_770.0, close_ms(BRK),
        10_300.0 if up else 9_900.0, 1.8, "warm", 10_300.0 if up else 9_900.0,
    )  # fmt: skip
    return dataclasses.replace(base, **changes)


def ctx(
    index: int, *, box: Box | None = None, closed: tuple[ClosedBox, ...] = (),
    trk: BreakoutTrack | None = None, now_ms: int | None = None,
    boosters: tuple[Booster, ...] = BOOSTERS,
) -> WaveCtx:  # fmt: skip
    rng = dataclasses.replace(
        warm_range_state(10_050.0, closed=closed), cursor_ms=open_ms(index), active=box
    )
    brk = BreakoutState("4h", open_ms(index), trk)
    now = close_ms(index) if now_ms is None else now_ms
    view: Breakout | None = None if trk is None else breakout_calc.to_contract(trk, now, RULES)
    return WaveCtx(now, rng, brk, view, boosters)


def at(
    state: WaveState, index: int, close: float = 10_100.0, **kwargs: Any
) -> tuple[WaveState, WaveInfo]:
    """喂下标 `index` 那一根（收盘价 `close`），上游状态由 `kwargs` 描述。"""
    return wave_calc.step(state, [mk(index, close - 50.0, close)], ctx(index, **kwargs), RULES)


def code(state: WaveState) -> str | None:
    return None if state.current is None else state.current.phase_code


# ---------------------------------------------------------------- 初始 / null 阶段
def test_init_state_is_empty() -> None:
    assert wave_calc.init_state() == WaveState(NO_CURSOR)


def test_null_phase_when_nothing_is_going_on() -> None:
    state, info = at(wave_calc.init_state(), 3)
    assert state == WaveState(open_ms(3))
    wave = info.wave
    assert (wave.dir, wave.phase, wave.phase_code) == (0, None, None)
    assert (wave.phase_label, wave.tip) == (RULES.wave.idle.label, RULES.wave.idle.tip)
    assert info.phase_duration.cur_h is None
    assert (info.phase_duration.median_h, info.phase_duration.n) == (None, 0)
    assert info.range is None
    assert info.breakout is None
    assert info.history == ()
    assert info.boosters == BOOSTERS


# ---------------------------------------------------------------- 每一次切换
# 每行：(切换前的上游状态, 切换后的上游状态, 前一阶段, 后一阶段)；两步分别落在给定的下标上。
A = {"box": BOX}  # 没有历史样本：一直算 forming
M = {"box": BOX, "closed": FIVE}  # 中位数 40 小时：下标 9 收盘时箱龄 40 小时
T = {"trk": track()}
Code = PhaseCode | None
TRANSITIONS: list[tuple[int, dict[str, Any], int, dict[str, Any], Code, Code]] = [
    (4, {}, 5, A, None, "forming"),
    (8, M, 9, M, "forming", "mature"),
    (9, A, BRK, T, "forming", "breakout"),
    (9, M, BRK, T, "mature", "breakout"),
    (9, M, BRK, {"trk": track(tp1_hit_ms=close_ms(BRK))}, "mature", "target"),
    (BRK + 1, T, BRK + 2, T, "breakout", "expansion"),
    (BRK + 1, T, BRK + 2, {"trk": track(tp1_hit_ms=close_ms(BRK + 2))}, "breakout", "target"),
    (BRK + 1, T, BRK + 2, {"trk": track(failed_ms=close_ms(BRK + 2))}, "breakout", "failed"),
    (BRK + 5, T, BRK + 6, T, "expansion", "target"),
    (BRK + 3, T, BRK + 4, {"trk": track(tp1_hit_ms=close_ms(BRK + 4))}, "expansion", "target"),
    (BRK + 3, T, BRK + 4, {"trk": track(failed_ms=close_ms(BRK + 4))}, "expansion", "failed"),
    (
        BRK + 6,
        T,
        BRK + 7,
        {"trk": track(tp1_hit_ms=1, failed_ms=close_ms(BRK + 7))},
        "target",
        "failed",
    ),
    (BRK + 11, T, BRK + 12, {}, "target", None),
    (BRK + 6, T, BRK + 7, A, "target", "forming"),
    (BRK + 2, {"trk": track(failed_ms=1)}, BRK + 12, {}, "failed", None),
    (BRK + 2, {"trk": track(failed_ms=1)}, BRK + 6, A, "failed", "forming"),
]


@pytest.mark.parametrize(("i0", "before", "i1", "after", "was", "now"), TRANSITIONS)
def test_phase_transition(
    i0: int, before: dict[str, Any], i1: int, after: dict[str, Any], was: Code, now: Code
) -> None:
    first, _ = at(wave_calc.init_state(), i0, 10_000.0, **before)
    assert code(first) == was
    second, info = at(first, i1, 10_100.0, **after)
    assert code(second) == now
    assert info.wave.phase_code == now
    assert second.cursor_ms == open_ms(i1)
    if was is None or first.current is None:
        assert second.history == ()
    else:
        done = WaveSeg(was, first.current.dir, close_ms(i0), 10_000.0, close_ms(i1), 10_100.0)
        assert second.history == (done,)
    if now is not None:
        assert second.current is not None
        assert (second.current.start_ms, second.current.start_px) == (close_ms(i1), 10_100.0)
        assert (second.current.end_ms, second.current.end_px) == (None, None)
        assert info.wave.phase == PHASE_CODES.index(now) + 1
        text = RULES.wave.phases[now]
        assert (info.wave.phase_label, info.wave.tip) == (text.label, text.tip)


def test_every_phase_is_reached_by_some_transition() -> None:
    assert {row[5] for row in TRANSITIONS} == {*PHASE_CODES, None}
    assert {row[4] for row in TRANSITIONS} == {*PHASE_CODES, None}


@pytest.mark.parametrize(
    ("index", "expected"),
    [
        (BRK, "breakout"),
        (BRK + 1, "breakout"),
        (BRK + 2, "expansion"),
        (BRK + 5, "expansion"),
        (BRK + 6, "target"),
        (BRK + 11, "target"),
    ],
)
def test_post_break_phase_follows_the_bar_clock(index: int, expected: str) -> None:
    # 破位后第 0 / 4 小时为确认，第 8–20 小时为延伸，第 24 小时起为目标达成或窗口结束
    state, _ = at(wave_calc.init_state(), index, trk=track())
    assert code(state) == expected


def test_forming_never_matures_without_enough_history() -> None:
    state, _ = at(wave_calc.init_state(), 8, box=BOX, closed=FIVE[:4])
    later, _ = at(state, 60, box=BOX, closed=FIVE[:4])
    assert (code(state), code(later)) == ("forming", "forming")
    assert later.history == ()
    assert later.current == state.current


def test_failure_outranks_targets_and_time() -> None:
    failed = track(failed_ms=close_ms(BRK + 1), tp1_hit_ms=close_ms(BRK))
    for index in (BRK + 1, BRK + 4, BRK + 9):
        state, _ = at(wave_calc.init_state(), index, trk=failed)
        assert code(state) == "failed"


@pytest.mark.parametrize("dir_", [1, -1])
def test_direction_is_zero_in_the_box_and_follows_the_break(dir_: Literal[1, -1]) -> None:
    boxed, info = at(wave_calc.init_state(), 7, box=BOX)
    assert boxed.current is not None
    assert (boxed.current.dir, info.wave.dir) == (0, 0)
    broke, info = at(boxed, BRK, trk=track(dir_))
    assert broke.current is not None
    assert (broke.current.dir, info.wave.dir) == (dir_, dir_)
    assert broke.history[-1].dir == 0


# ---------------------------------------------------------------- 历程与时长
def test_history_is_published_as_segments() -> None:
    state, _ = at(wave_calc.init_state(), 5, 10_000.0, box=BOX)
    state, _ = at(state, BRK, 10_300.0, trk=track())
    state, info = at(state, BRK + 2, 10_403.0, trk=track(), now_ms=close_ms(BRK + 2) + 90 * 60_000)
    first, second = info.history
    assert (first.phase_code, first.dir) == ("forming", 0)
    assert (first.start_ms, first.end_ms) == (close_ms(5), close_ms(BRK))
    assert first.change_pct == pytest.approx(3.0)
    assert first.duration_h == 20.0
    assert (second.phase_code, second.dir, second.duration_h) == ("breakout", 1, 8.0)
    assert second.change_pct == pytest.approx(1.0)
    assert info.wave.phase_code == "expansion"
    assert info.phase_duration.cur_h == 1.5


def test_phase_duration_compares_with_past_segments_of_the_same_phase() -> None:
    done = tuple(
        WaveSeg("breakout", 1, close_ms(i), 1.0, close_ms(i) + hours * H, 1.0)
        for i, hours in ((-90, 8), (-60, 4), (-30, 6))
    )
    other = WaveSeg("target", 1, close_ms(-20), 1.0, close_ms(-10), 1.0)
    start = WaveState(open_ms(BRK - 1), None, (*done, other))
    _, info = at(start, BRK, trk=track(), now_ms=close_ms(BRK) + 3 * H)
    assert info.phase_duration.cur_h == 3.0
    assert (info.phase_duration.median_h, info.phase_duration.n) == (6.0, 3)
    assert len(info.history) == 4


def test_history_is_capped() -> None:
    rules = with_section(RULES, "wave", history_max=2)
    old = tuple(WaveSeg("forming", 0, close_ms(i), 1.0, close_ms(i + 1), 1.0) for i in (-9, -7))
    start = WaveState(open_ms(4), WaveSeg("mature", 0, close_ms(4), 2.0), old)
    bar = mk(BRK, 10_250.0, 10_300.0)
    state, info = wave_calc.step(start, [bar], ctx(BRK, trk=track()), rules)
    assert [seg.phase_code for seg in state.history] == ["forming", "mature"]
    assert state.history[0] == old[1]
    assert len(info.history) == 2


# ---------------------------------------------------------------- 所依据的箱体
def test_range_comes_from_the_active_box() -> None:
    _, info = at(wave_calc.init_state(), 7, box=BOX, closed=FIVE)
    assert info.range is not None
    assert (info.range.lo, info.range.mid, info.range.hi) == (BOX_LOW, 10_100.0, BOX_HIGH)
    assert (info.range.brk_up_px, info.range.brk_dn_px) == (10_250.0, 9_950.0)


def test_range_follows_the_broken_box_then_the_last_closed_one() -> None:
    broken = closed_box(0, 11, high=20_400.0, low=20_000.0)
    trk = track(high=20_400.0, low=20_000.0)
    _, tracking = at(wave_calc.init_state(), BRK + 1, trk=trk, closed=(*FIVE, broken))
    assert tracking.range is not None
    assert (tracking.range.lo, tracking.range.hi) == (20_000.0, 20_400.0)
    assert (tracking.range.brk_up_px, tracking.range.brk_dn_px) == (20_500.0, 19_900.0)
    _, idle = at(wave_calc.init_state(), BRK + 20, closed=(*FIVE, broken))
    assert idle.wave.phase_code is None
    assert idle.range == tracking.range


# ---------------------------------------------------------------- 助推因子与破位透传
def test_breakout_and_boosters_pass_through() -> None:
    context = ctx(BRK + 3, trk=track())
    _, info = wave_calc.step(
        wave_calc.init_state(), [mk(BRK + 3, 10_250.0, 10_300.0)], context, RULES
    )
    assert info.breakout == context.breakout
    assert info.breakout is not None
    assert info.boosters == BOOSTERS


def test_missing_boosters_are_filled_with_unavailable_placeholders() -> None:
    _, empty = at(wave_calc.init_state(), 3, boosters=())
    assert tuple(b.id for b in empty.boosters) == BOOSTER_IDS
    assert all(not b.available and b.value is None for b in empty.boosters)
    labels = RULES.wave.boosters.labels
    assert [b.label for b in empty.boosters] == [labels[i] for i in BOOSTER_IDS]
    readings = {b.id: b.reading for b in empty.boosters}
    assert readings["F_zperp_24h"] == RULES.wave.boosters.accumulating
    assert readings["E_btc_qqq"] == RULES.wave.boosters.unavailable["E_btc_qqq"]
    # 只给了一部分（顺序还是乱的）：给了的原样用，缺的补占位
    _, partial = at(wave_calc.init_state(), 3, boosters=(BOOSTERS[4], BOOSTERS[0]))
    assert tuple(b.id for b in partial.boosters) == BOOSTER_IDS
    assert (partial.boosters[0], partial.boosters[4]) == (BOOSTERS[0], BOOSTERS[4])
    assert partial.boosters[1].available is False


# ---------------------------------------------------------------- 幂等与多根
def test_no_new_bar_keeps_the_state_and_refreshes_duration() -> None:
    state, _ = at(wave_calc.init_state(), 7, box=BOX)
    again, info = at(state, 7, box=BOX, now_ms=close_ms(7) + 5 * H)
    assert again is state
    assert info.phase_duration.cur_h == 5.0


def test_several_pending_bars_are_judged_once_at_the_last_one() -> None:
    bars = [mk(i, 10_050.0, 10_100.0 + i) for i in range(6, 9)]
    state, _ = wave_calc.step(wave_calc.init_state(), bars, ctx(8, box=BOX), RULES)
    assert state == WaveState(open_ms(8), WaveSeg("forming", 0, close_ms(8), 10_108.0))


def test_step_does_not_mutate_its_inputs() -> None:
    start, _ = at(wave_calc.init_state(), 7, box=BOX)
    snapshot = dataclasses.replace(start)
    at(start, BRK, trk=track())
    assert start == snapshot
