"""展示口径（规格 9.3 / 12.4）：方向、两个基准率、样本分级、样本内外、合并统计、命中组合。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

import pytest

from contract import Suspected
from market.p4.suspect_book import Book
from market.p4.suspect_state import Pick, SuspectState
from market.p4.suspect_truth import Truth
from market.p4.suspect_view import build_view, unavailable
from market.p4.suspect_weekly import catch_up, combo_rules_at
from quant.pivots.combos import ComboStat
from quant.pivots.models import load_pivot_rules, precision_of
from quant.pivots.truth import ConfirmedPivot, PivotKind, PivotRow
from quant.series import Bar
from quant.stats.wilson import wilson_interval

from ..helpers import DAY, T0
from .rig import H4, MONDAY, WEEK, row

RULES = load_pivot_rules()
M1 = ("X2", "X3")
"""让 M1 触发的条件。"""


def flat(count: int) -> tuple[Bar, ...]:
    """截至 T0 的平盘 4H 条，只用来数条数。"""
    return tuple(
        Bar(T0 - (k + 1) * H4, T0 - k * H4, 1.0, 1.0, 1.0, 1.0, 1.0, None, None, 1.0)
        for k in range(count - 1, -1, -1)
    )


def past(
    n: int, hits: int, on: Sequence[str] = M1, *, kind: PivotKind = "high", first: int = 10
) -> list[PivotRow]:
    """T0 之前的已决样本行，前 `hits` 行命中。"""
    return [row(T0 - (first + i) * H4, on, pivot=i < hits, kind=kind) for i in range(n)]


def book(rows: Sequence[PivotRow], *, bars: int = 600, pivots: int = 0) -> Book:
    """`pivots` 枚见顶拐点：极值之后第二根收盘才确认，容差内的三根条收盘时都还不知道。"""
    marks = tuple(
        ConfirmedPivot("high", 1.0, T0 - (20 + 10 * i) * H4, T0 - (17 + 10 * i) * H4)
        for i in range(pivots)
    )
    ordered = tuple(sorted(rows, key=lambda r: (r.bar_ms, r.kind)))
    return Book(T0, ordered, flat(bars), Truth(T0 - 2_000 * H4, T0, marks), RULES)


def state(fixed_ms: int = T0, week_ms: int | None = None, **thresholds: int) -> SuspectState:
    """`M1=60` 一类的参数改两个方向的阈值。"""
    picks = tuple(
        Pick(kind=kind, model_id=m.id, threshold=thresholds.get(m.id, m.threshold),
             fixed_ms=fixed_ms)
        for kind in ("high", "low") for m in RULES.models
    )  # fmt: skip
    return SuspectState(rule_version=RULES.rule_version, rows_from_ms=0, cursor_ms=T0,
                        week_ms=week_ms, picks=picks)  # fmt: skip


def view(rows: Sequence[PivotRow], at: SuspectState | None = None, **kw: int) -> Suspected:
    return build_view(book(rows, **kw), at or state(), ())


def test_unavailable_has_only_a_reason() -> None:
    assert unavailable("原因") == Suspected(available=False, reason="原因")


# ---------------------------------------------------------------- 当前方向
def test_a_new_high_is_judged_as_a_top() -> None:
    got = view([row(T0, (*M1, "X7"), pivot=None, missing=("X12",)), *past(40, 10)])
    assert (got.as_of_ms, got.rule_version) == (T0, "pivot-models-v1")
    assert {m.kind for m in got.models} == {"high"}
    assert [m.score for m in got.models] == [100, 0, 100, 0]
    assert [m.fired for m in got.models] == [True, False, True, False]
    assert (got.fired_high, got.fired_low) == (2, 0)
    m3 = got.models[2]
    assert [(f.id, f.label, f.hit, f.value) for f in m3.features] == [
        ("X7", "OI 骤降", True, 1.2346),
        ("X12", "强平放量", None, None),
        ("X2", "放量", True, 1.2346),
    ]


def test_a_new_low_is_judged_as_a_bottom() -> None:
    got = view([row(T0, M1, pivot=None, kind="low"), *past(40, 10), *past(35, 35, kind="low")])
    assert (got.fired_high, got.fired_low) == (0, 1)
    assert (got.models[0].n, got.models[0].precision_pct) == (35, 100.0)
    assert got.base_rate_rows_pct == 100.0


def test_a_bar_that_breaks_both_sides_takes_the_stronger_one() -> None:
    both = [row(T0, M1, pivot=None), row(T0, ("X2",), pivot=None, kind="low")]
    assert {m.kind for m in view(both).models} == {"high"}
    flipped = [replace(r, kind="low" if r.kind == "high" else "high") for r in both]
    assert {m.kind for m in view(flipped).models} == {"low"}


def test_without_a_new_extreme_both_sides_are_pooled() -> None:
    got = view([*past(20, 10), *past(20, 0, kind="low")])
    m1 = got.models[0]
    assert (m1.kind, m1.score, m1.fired) == (None, 0, False)
    assert all(f.hit is None and f.value is None for f in m1.features)
    assert (m1.n, m1.precision_pct, m1.sample_tag) == (40, 25.0, "low_confidence")
    assert got.base_rate_rows_pct == 25.0
    assert m1.lift == 1.0
    assert (got.fired_high, got.fired_low) == (0, 0)


def test_pooled_threshold_shows_the_stricter_one() -> None:
    at = state(M1=60)
    picks = tuple(
        p.model_copy(update={"threshold": 100}) if p.kind == "low" and p.model_id == "M1" else p
        for p in at.picks
    )
    assert view([], at.model_copy(update={"picks": picks})).models[0].threshold == 100
    assert view([], at).models[0].threshold == 60


# ---------------------------------------------------------------- 历史精度
def test_small_samples_never_show_a_precision() -> None:
    got = view([row(T0, M1, pivot=None), *past(29, 29)])
    m1 = got.models[0]
    assert (m1.n, m1.sample_tag) == (29, "insufficient")
    assert (m1.precision_pct, m1.ci_low_pct, m1.ci_high_pct, m1.lift) == (None,) * 4
    assert got.base_rate_rows_pct is None, "分母 29 行的基准率同样没有意义"
    m4 = got.models[3]
    assert (m4.n, m4.precision_pct, m4.sample_tag) == (0, None, "insufficient")


def test_interval_and_lift_against_the_rows_base_rate() -> None:
    quiet = past(60, 6, (), first=200)
    got = view([row(T0, M1, pivot=None), *past(40, 14), *quiet])
    m1, interval = got.models[0], wilson_interval(14, 40)
    assert interval is not None
    assert got.base_rate_rows_pct == 20.0
    assert (m1.precision_pct, m1.lift) == (35.0, 1.75)
    assert (m1.ci_low_pct, m1.ci_high_pct) == tuple(round(v * 100, 2) for v in interval)


def test_two_base_rates_have_different_denominators() -> None:
    got = view([row(T0, M1, pivot=None), *past(40, 20)], bars=600, pivots=10)
    assert got.base_rate_all_pct == 5.0, "10 枚 × 3 根 ÷ 600 根"
    assert got.base_rate_rows_pct == 50.0
    few = view([], bars=29, pivots=1)
    assert few.base_rate_all_pct == round(3 / 58 * 100, 2), "两个方向合并：分母是条数 × 2"
    assert view([], bars=10).base_rate_all_pct is None


def test_out_of_sample_rows_are_preferred() -> None:
    inside, outside = past(50, 50, first=100), past(30, 6)
    fixed = T0 - 50 * H4
    m1 = view([row(T0, M1, pivot=None), *inside, *outside], state(fixed)).models[0]
    assert (m1.n, m1.precision_pct, m1.in_sample) == (30, 20.0, False)
    m1 = view([row(T0, M1, pivot=None), *inside, *outside[1:]], state(fixed)).models[0]
    assert (m1.n, m1.in_sample) == (79, True)


@pytest.mark.parametrize("split", [5, 29, 30, 45])
def test_single_side_equals_precision_of(split: int) -> None:
    """单一方向的展示数字就是 `precision_of` 的结果，不是另一套算法。"""
    rows = [*past(split, split // 3), *past(40, 9, first=300)]
    at = state(T0 - 200 * H4)
    whole = book([row(T0, M1, pivot=None), *rows])
    m1, model = build_view(whole, at, ()).models[0], RULES.models[0]
    want = precision_of(model, at.pick("high", model).as_quant(), whole.rows, "high",
                        whole.rates("high", T0).rows, T0, RULES)  # fmt: skip
    assert (m1.n, m1.in_sample) == (want.n, want.in_sample)
    assert want.precision is not None
    assert m1.precision_pct == round(want.precision * 100, 2)


def test_pooled_out_of_sample_counts_both_sides() -> None:
    rows = [*past(16, 8), *past(16, 0, kind="low"), *past(60, 60, first=200)]
    m1 = view(rows, state(T0 - 100 * H4)).models[0]
    assert (m1.n, m1.precision_pct, m1.in_sample) == (32, 25.0, False)


def test_only_the_rolling_window_counts() -> None:
    old = past(100, 100, first=365 * 6 + 5)
    got = view([row(T0, M1, pivot=None), *past(40, 10), *old])
    assert (got.models[0].n, got.base_rate_rows_pct) == (40, 25.0)
    assert got.combos is not None
    assert got.combos.rows_total == 41
    assert got.combos.rows_done == 40


def test_rows_confirmed_on_their_own_close_are_left_out() -> None:
    """收盘那一刻拐点就已确认的行：精度、基准率、行数都不含它们。"""
    now, later = row(T0, M1, pivot=None), past(40, 10)
    known = [row(T0 - (100 + i) * H4, M1, after=0) for i in range(20)]
    got = view([now, *later, *known])
    assert got == view([now, *later])
    assert (got.models[0].n, got.models[0].precision_pct) == (40, 25.0)
    assert got.combos is not None
    assert (got.combos.rows_total, got.combos.rows_done) == (41, 40)


# ---------------------------------------------------------------- 组合库
def stat(name: str, lb: float, *, active: bool = True, kind: PivotKind = "high") -> ComboStat:
    return ComboStat(MONDAY - WEEK, name, kind, 40, 20, 0.5, lb, 2.0, 0.001, True, active, 3,
                     MONDAY - WEEK if active else None)  # fmt: skip


def test_combo_summary_and_hits() -> None:
    stats = [stat("X2+X3", 0.4), stat("X2+X3+X5", 0.6), stat("X2+X5", 0.5, active=False),
             stat("X2+X8", 0.9), stat("X2+X3", 0.8, kind="low")]  # fmt: skip
    rows = [row(T0, ("X2", "X3", "X5"), pivot=None), *past(3, 1)]
    got = build_view(book(rows), state(week_ms=MONDAY - WEEK), stats).combos
    assert got is not None
    assert (got.active, got.total, got.rows_total, got.rows_done) == (4, 5, 4, 3)
    assert (got.reestimated_ms, got.next_ms) == (MONDAY - WEEK, MONDAY)
    assert [(h.combo_id, h.label, h.kind) for h in got.active_hits] == [
        ("X2+X3+X5", "放量 + 长影线 + CVD 背离", "high"),
        ("X2+X3", "放量 + 长影线", "high"),
    ]


def test_at_most_five_combo_hits() -> None:
    names = ["X2+X3", "X2+X4", "X2+X5", "X3+X4", "X3+X5", "X4+X5"]
    stats = [stat(name, 0.3 + i / 100) for i, name in enumerate(names)]
    got = build_view(book([row(T0, ("X2", "X3", "X4", "X5"), pivot=None)]), state(), stats).combos
    assert got is not None
    assert [h.combo_id for h in got.active_hits] == names[:0:-1]


def test_never_estimated_still_tells_the_library_size() -> None:
    got = view([]).combos
    assert got is not None
    assert (got.total, got.active, got.reestimated_ms, got.next_ms) == (240, 0, None, MONDAY)


def test_delayed_conditions_join_one_by_one() -> None:
    """X10 满 180 天、X12 还没满：只加入 X10，不等另一个。"""
    old, young = T0 - 181 * DAY, T0 - 100 * DAY
    rows = [row(old, ("X10",), missing=("X12",)), row(young, ("X12",))]
    rules, days = combo_rules_at(book(rows), T0)
    assert (dict(rules.delayed_conditions), days) == ({"X10": 180}, 180)
    none, zero = combo_rules_at(book([row(young, ("X12", "X10"))]), T0)
    assert (dict(none.delayed_conditions), zero) == ({}, 0)
    got = view(rows).combos
    assert got is not None
    assert got.total == 2 * (45 + 120)


# ---------------------------------------------------------------- 每周重估的阈值
def test_threshold_change_resets_the_out_of_sample_clock(store: object) -> None:
    """换了阈值才重新计样本外；没换的保留原来的选定时刻。"""
    from market.p4.storage import P4Store

    assert isinstance(store, P4Store)
    week = MONDAY - WEEK
    rows = [
        *(row(week - (5 + i) * H4, ("X2",), pivot=i < 30) for i in range(40)),
        *(row(week - (60 + i) * H4, M1, pivot=i < 5) for i in range(40)),
    ]
    start = state(fixed_ms=T0 - 300 * H4)
    after = catch_up(store, book(rows), start, caught_up=True)
    by_key = {(p.kind, p.model_id): (p.threshold, p.fixed_ms) for p in after.picks}
    assert by_key["high", "M1"] == (60, week)
    assert by_key["low", "M1"] == (100, T0 - 300 * H4)
    assert after.week_ms == week
    waiting = catch_up(store, book(rows), start, caught_up=False)
    assert waiting == start
