"""calc/breakout 的两处口径开关：新箱体成立后继续跟踪旧破位、到达目标只数破位之后的 K 线。

标准箱体 [10,000, 10,200]，向上确认位 10,250、TP1 10,350、TP2 10,430；破位在下标 B 那根收盘。
"""

from __future__ import annotations

import dataclasses

import pytest

from contract import Breakout, TrackedBreakout
from market.calc import breakout as breakout_calc
from market.calc import range as range_calc
from market.calc.ended import newly_ended
from market.calc.state_codec import dump_state, load_state
from market.calc.states import Box, BreakoutState, BreakoutTrack, RangeState
from market.calc.types_p2 import BreakoutCtx, RangeCtx
from market.domain_p2 import BarAgg
from market.rules.structure_model import StructureRules

from .box_helpers import ATR, close_ms, closed_box, mk, open_ms, synthetic_series, with_section
from .breakout_helpers import BASE, RULES, UP_BREAKER, B, broken, range_state

KEEP = with_section(RULES, "breakout", track_with_new_box=True)
NEXT_BAR = with_section(RULES, "breakout", count_from_next_bar=True)
BOX = broken(1)
NEW_BOX = Box(open_ms(B + 1), close_ms(B + 6), 10_340.0, 10_180.0, ATR)
QUIET = [mk(B + 1, 10_180.0, 10_210.0), *(mk(B + i, 10_240.0, 10_300.0) for i in range(2, 7))]
"""破位之后横盘六根（10,180 – 10,340，没到 TP1、也没收回旧箱体），第六根收盘时新箱体成立。"""


class _Feed:
    """逐根喂 K 线，每根都配上处理到同一根的箱体状态。"""

    def __init__(self, rules: StructureRules, breaker: BarAgg = UP_BREAKER) -> None:
        self.rules = rules
        self.seen: list[BarAgg] = [*BASE]
        self.state: BreakoutState = breakout_calc.init_state("4h")
        self.view: Breakout | None = None
        self.bar(breaker, range_state(B, BOX))

    def bar(self, bar: BarAgg, boxes: RangeState) -> None:
        self.seen.append(bar)
        self.boxes = boxes
        ctx = BreakoutCtx(bar.close_ms, boxes)
        self.state, self.view = breakout_calc.step(self.state, self.seen, ctx, self.rules)

    @property
    def active(self) -> BreakoutTrack:
        assert self.state.active is not None
        return self.state.active

    def prior(self) -> TrackedBreakout | None:
        now_ms = self.seen[-1].close_ms
        return breakout_calc.prior_breakout(self.state, self.boxes, now_ms, self.rules)


def _coexisting(rules: StructureRules) -> _Feed:
    """旧破位还在跟踪期内，新箱体刚成立（破位后 24 小时）。"""
    feed = _Feed(rules)
    for i, bar in enumerate(QUIET, start=1):
        feed.bar(bar, range_state(B + i, BOX, active=NEW_BOX if i == 6 else None))
    return feed


# ---------------------------------------------------------------- 新旧并存
def test_by_default_the_new_box_still_ends_the_old_track() -> None:
    feed = _coexisting(RULES)
    assert feed.state.active is None
    assert [t.ended_ms for t in feed.state.past] == [close_ms(B + 6)]
    assert feed.view is None
    assert feed.prior() is None


def test_the_old_track_lives_on_beside_the_new_box() -> None:
    feed = _coexisting(KEEP)
    assert feed.active.brk_ms == close_ms(B)
    assert feed.state.past == ()
    assert feed.view is None  # 有箱体时 `breakout` 必须为空：旧破位只从 `prior_breakout` 出
    prior = feed.prior()
    assert prior is not None
    assert (prior.range.start_ms, prior.range.end_ms) == (BOX.start_ms, BOX.end_ms)
    assert (prior.range.high, prior.range.low, prior.range.exit_dir) == (BOX.high, BOX.low, 1)
    assert (prior.breakout.age_h, prior.breakout.tp1_hit) == (24.0, False)


def test_hits_and_failures_keep_counting_after_the_new_box() -> None:
    feed = _coexisting(KEEP)
    feed.bar(mk(B + 7, 10_260.0, 10_330.0), range_state(B + 7, BOX, active=NEW_BOX))  # 最高 10,360
    prior = feed.prior()
    assert prior is not None
    assert (prior.breakout.tp1_hit, prior.breakout.tp2_hit, prior.breakout.failed) == (
        True, False, False,
    )  # fmt: skip
    feed.bar(mk(B + 8, 10_190.0, 10_200.0), range_state(B + 8, BOX, active=NEW_BOX))
    prior = feed.prior()
    assert prior is not None
    assert prior.breakout.failed is True  # 收在 10,200：刚好回到被破的上沿也算回到箱内


def test_the_window_still_ends_a_coexisting_track() -> None:
    feed = _coexisting(KEEP)
    for i in range(7, 12):
        feed.bar(mk(B + i, 10_240.0, 10_300.0), range_state(B + i, BOX, active=NEW_BOX))
    assert feed.prior() is not None  # 第 44 小时
    before = feed.state
    last = mk(B + 12, 10_260.0, 10_330.0)  # 第 48 小时收盘，这一根顺手摸到 TP1
    feed.bar(last, range_state(B + 12, BOX, active=NEW_BOX))
    assert feed.state.active is None
    assert feed.prior() is None
    (ended,) = newly_ended(before, feed.state, KEEP)
    assert (ended.box_start_ms, ended.ended_ms) == (BOX.start_ms, close_ms(B + 12))
    assert ended.breakout.tp1_hit is True


def test_a_bar_past_the_window_only_ends_the_track() -> None:
    """中间缺了几根、下一根收盘已是第 60 小时：它越过 TP2 也不算这次破位的，只用来结束跟踪。"""
    feed = _coexisting(KEEP)
    late = mk(B + 15, 10_260.0, 10_330.0, high=10_500.0)
    feed.bar(late, range_state(B + 15, BOX, active=NEW_BOX))
    (old,) = feed.state.past
    assert (old.ended_ms, old.tp1_hit_ms, old.tp2_hit_ms) == (close_ms(B + 15), None, None)
    assert old.extreme_px < 10_350.0


def test_a_new_break_takes_over_from_the_coexisting_track() -> None:
    feed = _coexisting(KEEP)
    for i in range(7, 9):
        feed.bar(mk(B + i, 10_240.0, 10_300.0), range_state(B + i, BOX, active=NEW_BOX))
    before = feed.state
    second = closed_box(B + 1, 9, high=NEW_BOX.high, low=NEW_BOX.low, exit_dir=1)  # 在 B + 9 被破
    feed.bar(mk(B + 9, 10_290.0, 10_385.0), range_state(B + 9, BOX, second))  # 最高 10,390
    assert feed.active.box_start_ms == second.start_ms
    assert feed.view is not None
    assert feed.view.brk_ms == close_ms(B + 9)
    assert feed.prior() is None  # 箱体没了，旧破位也已被顶替
    (old,) = feed.state.past
    assert old.ended_ms == close_ms(B + 9)
    # 顶替它的那一根仍在旧破位的跟踪期内：先计入（摸到旧的 TP1 10,350），再结束
    assert old.tp1_hit_ms == close_ms(B + 9)
    assert [e.breakout.tp1_hit for e in newly_ended(before, feed.state, KEEP)] == [True]


def test_the_prior_view_needs_the_box_it_came_from() -> None:
    """箱体历史里已经找不到被破的那个箱体（保留个数太小）：不编一个出来。"""
    feed = _coexisting(KEEP)
    gone = dataclasses.replace(feed.boxes, closed=())
    assert breakout_calc.prior_breakout(feed.state, gone, close_ms(B + 6), KEEP) is None


def test_nothing_is_shown_while_the_switch_is_off_even_with_a_live_track() -> None:
    """只看开关，不靠「关着时状态里不会剩下跟踪」这个推论。"""
    feed = _coexisting(KEEP)
    assert feed.prior() is not None
    assert breakout_calc.prior_breakout(feed.state, feed.boxes, close_ms(B + 6), RULES) is None


def test_no_new_bar_keeps_the_coexisting_state() -> None:
    feed = _coexisting(KEEP)
    ctx = BreakoutCtx(close_ms(B + 6) + 60_000, feed.boxes)
    again, view = breakout_calc.step(feed.state, feed.seen, ctx, KEEP)
    assert again is feed.state
    assert view is None


# ---------------------------------------------------------------- 到达目标从哪一根数起
WICK = mk(B, 10_200.0, 10_300.0, high=10_440.0)  # 破位那根的上影线直接越过 TP2


def test_the_break_bar_counts_by_default() -> None:
    feed = _Feed(RULES, WICK)
    assert (feed.active.tp1_hit_ms, feed.active.tp2_hit_ms) == (close_ms(B), close_ms(B))
    assert feed.view is not None
    assert (feed.view.tp1_hit, feed.view.tp1_on_break_bar) == (True, True)


def test_only_later_bars_count_when_the_switch_is_on() -> None:
    feed = _Feed(NEXT_BAR, WICK)
    assert (feed.active.tp1_hit_ms, feed.active.tp2_hit_ms) == (None, None)
    assert feed.view is not None
    assert (feed.view.tp1_hit, feed.view.tp2_hit) == (False, False)
    assert feed.view.tp1_on_break_bar is True  # 破位那根越过 TP1 仍如实写明
    assert feed.view.ext_w == 1.2  # 延伸幅度照旧含破位那根
    feed.bar(mk(B + 1, 10_260.0, 10_300.0, high=10_350.0), range_state(B + 1, BOX))
    assert feed.active.tp1_hit_ms == close_ms(B + 1)  # 刚好碰到 10,350 就算
    assert feed.active.tp2_hit_ms is None
    assert feed.view.tp1_on_break_bar is True


@pytest.mark.parametrize("rules", [RULES, NEXT_BAR])
@pytest.mark.parametrize(("high", "crossed"), [(10_349.9, False), (10_350.0, True)])
def test_tp1_on_break_bar_is_a_fact_not_a_setting(
    rules: StructureRules, high: float, crossed: bool
) -> None:
    feed = _Feed(rules, mk(B, 10_200.0, 10_300.0, high=high))
    assert feed.view is not None
    assert feed.view.tp1_on_break_bar is crossed
    feed.bar(mk(B + 1, 10_260.0, 10_300.0, high=10_500.0), range_state(B + 1, BOX))
    assert feed.view.tp1_on_break_bar is crossed  # 之后的 K 线不改变这件事


# ---------------------------------------------------------------- 与真实箱体联动
SERIES = synthetic_series()


def _bar_by_bar(rules: StructureRules, count: int) -> tuple[RangeState, BreakoutState, int]:
    """逐根推进箱体与破位；第三项是新旧并存的根数。"""
    rng = range_calc.init_state("4h", rules)
    brk = breakout_calc.init_state("4h")
    together = 0
    for end in range(1, count + 1):
        seen = SERIES[:end]
        now = seen[-1].close_ms
        rng, _ = range_calc.step(rng, seen, RangeCtx(now, None), rules)
        brk, view = breakout_calc.step(brk, seen, BreakoutCtx(now, rng), rules)
        prior = breakout_calc.prior_breakout(brk, rng, now, rules)
        assert view is None or prior is None
        assert (view is None) or rng.active is None
        together += prior is not None
    return rng, brk, together


def _tracks(state: BreakoutState) -> list[BreakoutTrack]:
    return [*state.past, *([state.active] if state.active else [])]


def test_keeping_old_tracks_never_loses_or_reorders_a_breakout() -> None:
    _, off, none = _bar_by_bar(RULES, len(SERIES))
    _, kept, together = _bar_by_bar(KEEP, len(SERIES))
    assert (none, together > 0) == (0, True)  # 这段行情里确实有新旧并存
    assert [t.brk_ms for t in _tracks(kept)] == [t.brk_ms for t in _tracks(off)]
    for old, new in zip(_tracks(off), _tracks(kept), strict=True):
        if new.ended_ms is not None:
            assert old.ended_ms is not None
            assert new.ended_ms >= old.ended_ms
        # 跟得更久只会多记，已经记下的时刻不变
        for name in ("tp1_hit_ms", "tp2_hit_ms", "failed_ms"):
            seen = getattr(old, name)
            assert seen is None or getattr(new, name) == seen


def test_counting_from_the_next_bar_only_moves_hits_later() -> None:
    _, off, _ = _bar_by_bar(RULES, len(SERIES))
    _, later, _ = _bar_by_bar(NEXT_BAR, len(SERIES))
    moved = 0
    for old, new in zip(_tracks(off), _tracks(later), strict=True):
        assert new.tp1_on_break_bar == old.tp1_on_break_bar == (old.tp1_hit_ms == old.brk_ms)
        assert new.tp1_hit_ms != new.brk_ms
        assert (new.failed_ms, new.extreme_px) == (old.failed_ms, old.extreme_px)
        moved += new.tp1_hit_ms != old.tp1_hit_ms
    assert moved > 0


@pytest.mark.parametrize("split", [57, 200, 333, 419])
def test_restarting_midway_gives_the_same_tracks(split: int) -> None:
    """停在任意一根、状态落库再读回来接着算，与一口气跑完相同。"""
    rules = with_section(KEEP, "breakout", count_from_next_bar=True)
    full_range, full, _ = _bar_by_bar(rules, len(SERIES))
    _, head, _ = _bar_by_bar(rules, split)
    resumed = load_state(BreakoutState, dump_state(head))
    ctx = BreakoutCtx(SERIES[-1].close_ms, full_range)
    state, _ = breakout_calc.step(resumed, SERIES, ctx, rules)
    assert state == full
    assert breakout_calc.step(state, SERIES, ctx, rules)[0] is state  # 重复执行不再改变
