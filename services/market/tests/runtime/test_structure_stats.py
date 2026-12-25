"""结构口径对照的统计：窗口边界、样本下限、共有事件抵消、多重检验与写死的推荐判法。"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import replace
from typing import Literal

import pytest

from market.runtime._structure_replay import EventFact
from market.runtime._structure_stats import (
    Cell,
    Gap,
    Perf,
    Returns,
    Sample,
    adjusted,
    advise,
    gap_between,
    perf_of,
)
from quant.outcomes import load_outcome_rules
from quant.series import DAY_MS, HOUR_MS, Bar

RULES = load_outcome_rules()
MIN_N = RULES.min_n
T0 = 1_609_459_200_000  # 2021-01-01 00:00 UTC
QUARTER = HOUR_MS // 4
DAYS = 700
MIDDLE = T0 + DAYS * DAY_MS // 2


def bars(count: int, *, step: float = 1.0) -> tuple[Bar, ...]:
    """每根 15m 涨 `step` 的直线行情，从 1,000 起。"""
    return tuple(
        Bar(T0 + i * QUARTER, T0 + (i + 1) * QUARTER, 1000 + i * step, 1000 + (i + 1) * step,
            1000 + i * step, 1000 + (i + 1) * step, 1.0, 0.5, 0.5, 1.0)
        for i in range(count)
    )  # fmt: skip


def event(
    ts_ms: int, dir_: Literal[1, -1, 0] = 1, *, price: float | None = 1000.0, key: str = "e"
) -> EventFact:
    return EventFact("target_hit", dir_, ts_ms, price, key)


def samples(values: Sequence[float], *, key: str = "s", gap_ms: int = DAY_MS) -> list[Sample]:
    return [
        Sample((f"{key}{i}", T0 + i * gap_ms), T0 + i * gap_ms, value)
        for i, value in enumerate(values)
    ]


def gap(base: Sequence[Sample], other: Sequence[Sample], middle_ms: int | None = MIDDLE) -> Gap:
    return gap_between("target_hit", base, other, min_n=MIN_N, middle_ms=middle_ms)


# ---------------------------------------------------------------- 表现
def test_a_bearish_event_scores_when_the_price_falls() -> None:
    up, down = Returns(bars(96), T0 + DAY_MS, RULES).samples([event(T0), event(T0, -1)])
    assert up.ret_pct == pytest.approx(9.6)
    assert down.ret_pct == pytest.approx(-9.6)


def test_a_window_ending_exactly_at_the_end_counts_one_ms_later_does_not() -> None:
    """封条就在这里：终点之后的行情明明在手里，也不许用。"""
    history = bars(4 * 96)
    end_ms = T0 + 2 * DAY_MS
    returns = Returns(history, end_ms, RULES)
    assert len(returns.samples([event(end_ms - DAY_MS)])) == 1
    assert returns.samples([event(end_ms - DAY_MS + 1)]) == ()
    assert all(bar.close_ms <= end_ms for bar in returns._bars)


def test_events_without_direction_price_or_coverage_are_left_out() -> None:
    returns = Returns(bars(96), T0 + 3 * DAY_MS, RULES)
    assert returns.samples([event(T0, 0), event(T0, price=None)]) == ()
    assert returns.samples([event(T0 + DAY_MS)]) == ()  # 窗口没越界，但那段没有 K 线


def test_too_few_samples_give_counts_only() -> None:
    few = perf_of("target_hit", 40, samples([1.0] * (MIN_N - 1)), MIN_N)
    assert (few.events, few.n, few.avg_pct, few.win_pct) == (40, MIN_N - 1, None, None)
    enough = perf_of("target_hit", 40, samples([1.0, -0.5] * (MIN_N // 2)), MIN_N)
    assert enough.avg_pct == pytest.approx(0.25)
    assert enough.win_pct == pytest.approx(50)


def test_overlapping_windows_are_counted_once_in_n_eff() -> None:
    hourly = perf_of("target_hit", 48, samples([1.0] * 48, gap_ms=HOUR_MS), MIN_N)
    assert (hourly.n, hourly.n_eff) == (48, 2)


# ---------------------------------------------------------------- 与现状之差
def test_identical_samples_are_not_tested() -> None:
    base = samples([1.0, -1.0] * 50)
    same = gap(base, base)
    assert (same.is_same, same.diff_pct, same.t, same.p) == (True, 0.0, None, None)


def test_the_same_event_at_another_time_is_one_added_and_one_removed() -> None:
    base = samples([1.0] * 40)
    moved = [replace(base[0], key=("s0", T0 + HOUR_MS), ts_ms=T0 + HOUR_MS), *base[1:]]
    found = gap(base, moved)
    assert (found.added, found.removed, found.is_same) == (1, 1, False)
    assert (found.added_avg_pct, found.removed_avg_pct) == (None, None)  # 一个样本不给平均值


@pytest.mark.parametrize("short", ["base", "other"])
def test_a_side_below_the_floor_gets_no_difference(short: str) -> None:
    long_, few = samples([1.0] * 100), samples([2.0] * (MIN_N - 1), key="f")
    found = gap(few, long_) if short == "base" else gap(long_, few)
    assert (found.diff_pct, found.t, found.p) == (None, None, None)


def test_a_section_without_a_middle_is_listed_but_never_tested() -> None:
    rng = random.Random(5)  # noqa: S311 - 可复现的假样本
    base = samples([rng.gauss(0, 1) for _ in range(200)])
    found = gap(base, base[:120], middle_ms=None)
    assert found.diff_pct is not None
    assert (found.t, found.p, found.steady) == (None, None, False)


def test_removing_noise_is_not_significant_removing_losers_is() -> None:
    rng = random.Random(7)  # noqa: S311 - 可复现的假样本
    base = samples([rng.gauss(0, 1) for _ in range(DAYS)])
    noise = gap(base, [s for i, s in enumerate(base) if i % 3])
    assert noise.p is not None
    assert noise.p > 0.05
    winners = gap(base, [s for s in base if s.ret_pct > -0.5])
    assert winners.p is not None
    assert winners.p < 1e-6
    assert winners.steady
    assert winners.diff_pct is not None
    assert winners.diff_pct > 0.3


def test_the_test_does_not_mistake_overlap_for_evidence() -> None:
    """同一天里挤着一串事件时，它们的收益几乎是同一个数：样本翻多少倍，证据都不该变多。

    纯噪声重复 200 次，5% 门槛下的误报应当在 5% 上下；把重叠样本当独立的会高出好几倍。
    """
    hits = 0
    for seed in range(200):
        rng = random.Random(seed)  # noqa: S311 - 可复现的假样本
        base, other = [], []
        for day in range(0, DAYS, 3):
            value, kept = rng.gauss(0, 1), rng.random() < 0.5
            burst = [
                Sample((f"{day}-{i}", T0 + day * DAY_MS + i * HOUR_MS),
                       T0 + day * DAY_MS + i * HOUR_MS, value)
                for i in range(6)
            ]  # fmt: skip
            base += burst
            other += burst if kept else []
        found = gap(base, other)
        hits += found.p is not None and found.p < 0.05
    assert hits / 200 < 0.10


def test_a_difference_that_flips_between_halves_is_not_steady() -> None:
    half = DAYS // 2
    base = samples([0.0] * DAYS)
    other = [
        replace(s, key=(f"o{i}", s.ts_ms), ret_pct=2.0 if i < half else -1.0)
        for i, s in enumerate(base)
    ]
    assert not gap(base, other).steady
    early_only = [s for s in other if s.ts_ms < MIDDLE]
    assert not gap(base, early_only).steady  # 后半段没有样本，谈不上稳


# ---------------------------------------------------------------- 校正与推荐
def cell(
    value: str, p: float | None, diff: float, *, steady: bool = True, rule: str = "cvd_divergence"
) -> Cell:
    perf = Perf(rule, 200, 200, 150, 1.0, 55.0)
    return Cell(
        "min_gap_bars", value, perf, Gap(rule, 0, 50, None, 0.1, diff, 2.0, p, None, steady)
    )


def test_every_tested_cell_is_corrected_together() -> None:
    fixed = adjusted([cell("2", 0.01, 0.5), cell("3", None, 0.0), cell("4", 0.04, 0.5)])
    assert [c.gap.q for c in fixed] == [pytest.approx(0.02), None, pytest.approx(0.04)]
    assert adjusted([]) == ()


def test_a_clear_steady_gain_is_recommended_at_the_first_tier_that_has_it() -> None:
    cells = adjusted([cell("2", 0.2, 0.3), cell("3", 0.001, 0.6), cell("4", 0.001, 0.9)])
    advice = advise("min_gap_bars", cells, MIN_N)
    assert (advice.value, advice.keep) == ("3", False)
    assert "200 个样本" in advice.reason


@pytest.mark.parametrize(
    ("cells", "told"),
    [
        ([cell("2", 0.04, 0.5), cell("3", 0.9, 0.1)], "p = 0.08"),
        ([cell("2", 0.001, 0.5, steady=False)], "方向相反"),
        ([cell("2", 0.001, -0.5)], "2 档显著变差"),
        ([cell("2", 0.001, 0.5), cell("2", 0.001, -0.5, rule="divergence_confirmed")], "变差"),
    ],
    ids=["校正后不够显著", "前后两半不同向", "变差", "另一条规则变差"],
)
def test_anything_short_of_that_keeps_the_current_value(cells: list[Cell], told: str) -> None:
    advice = advise("min_gap_bars", adjusted(cells), MIN_N)
    assert (advice.value, advice.keep) == ("1", True)
    assert advice.reason.startswith("没有足够证据改变现状")
    assert told in advice.reason


def test_nothing_tested_says_so_instead_of_guessing() -> None:
    advice = advise("min_gap_bars", [cell("2", None, 0.0)], MIN_N)
    assert (advice.value, advice.keep) == ("1", True)
    assert f"样本不足 {MIN_N} 个" in advice.reason


def test_p_values_follow_the_normal_tail() -> None:
    rng = random.Random(3)  # noqa: S311 - 可复现的假样本
    base = samples([rng.gauss(0, 1) for _ in range(300)])
    found = gap(base, base[:200])
    assert found.t is not None
    assert found.p == pytest.approx(math.erfc(abs(found.t) / math.sqrt(2)))
