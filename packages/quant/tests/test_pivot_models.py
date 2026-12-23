"""四个并行模型：打分、每周重选阈值、样本内外的精度（规格 6.3）。"""

from __future__ import annotations

import itertools
from dataclasses import replace

import pytest

from quant.pivots.conditions import CONDITION_IDS
from quant.pivots.models import (
    ModelRule,
    ThresholdPick,
    precision_of,
    score_model,
    select_threshold,
)
from quant.stats.wilson import wilson_interval

from .pivot_world import H4, RULES, condition_values, sample_row

M1, M2, M3, M4 = RULES.models
FAR = 10_000 * H4


def _fires(model: ModelRule, hits: tuple[str, ...]) -> bool:
    return score_model(model, condition_values(hits), model.threshold).fired


def test_default_points_equal_the_boolean_forms() -> None:
    def expected(on: set[str]) -> tuple[bool, ...]:
        return (
            "X2" in on and bool(on & {"X3", "X4"}),
            {"X5", "X6"} <= on,
            "X7" in on and bool(on & {"X12", "X2"}),
            {"X8", "X9", "X11"} <= on,
        )

    used = ("X2", "X3", "X4", "X5", "X6", "X7", "X8", "X9", "X11", "X12")
    for size in range(4):
        for hits in itertools.combinations(used, size):
            assert tuple(_fires(m, hits) for m in RULES.models) == expected(set(hits)), hits


def test_score_is_capped_and_gated() -> None:
    full = score_model(M1, condition_values(("X2", "X3", "X4")), 100)
    assert (full.score, full.threshold, full.fired, full.unavailable) == (100, 100, True, ())
    gated = score_model(M1, condition_values(("X2", "X3"), gate=False), 100)
    assert (gated.score, gated.fired) == (0, False)
    unknown = score_model(M1, condition_values(("X2", "X3"), gate=None), 100)
    assert (unknown.score, unknown.fired, unknown.unavailable) == (0, False, ("X1",))


def test_unavailable_conditions_are_listed_not_counted() -> None:
    got = score_model(M3, condition_values(("X7", "X2"), ("X12", "X5")), 100)
    assert (got.score, got.fired, got.unavailable) == (100, True, ("X12",))


def test_all_twelve_conditions_are_required() -> None:
    with pytest.raises(ValueError, match="X9"):
        score_model(M4, [c for c in condition_values() if c.id != "X9"], 100)
    assert len(condition_values()) == len(CONDITION_IDS)


def _rows(spec: list[tuple[int, tuple[str, ...], float]]) -> list[object]:
    """`(行数, 命中的条件, 命中率)` → 连续的样本行。"""
    out, index = [], 0
    for count, hits, rate in spec:
        for i in range(count):
            out.append(sample_row(index, hits, pivot=i < round(count * rate)))
            index += 1
    return out  # type: ignore[return-value]


def test_threshold_takes_the_most_precise_reachable_point() -> None:
    # 只有 X2 的 40 行（得 60 分）精度 0.5；X2 + X3（100 分）40 行精度 0.25。
    rows = _rows([(40, ("X2",), 0.5), (40, ("X2", "X3"), 0.25), (40, ("X3",), 0.1)])
    pick = select_threshold(M1, rows, "high", FAR // 10, RULES)  # type: ignore[arg-type]
    assert pick == ThresholdPick("M1", 60, FAR // 10), "≥60 分精度 0.375，高于 ≥40 与 100"


def test_threshold_ties_take_the_higher_point_and_sparse_points_are_skipped() -> None:
    tied = _rows([(40, ("X2",), 0.5), (40, ("X2", "X3"), 0.5)])
    assert select_threshold(M1, tied, "high", FAR // 10, RULES).threshold == 100  # type: ignore[arg-type]
    sparse = _rows([(40, ("X2",), 0.2), (29, ("X2", "X3"), 1.0)])
    assert select_threshold(M1, sparse, "high", FAR // 10, RULES).threshold == 60  # type: ignore[arg-type]
    few = _rows([(29, ("X2", "X3"), 1.0)])
    assert select_threshold(M1, few, "high", 500 * H4, RULES) == ThresholdPick("M1", 100, 500 * H4)  # type: ignore[arg-type]


def test_threshold_only_sees_rows_decided_inside_the_window() -> None:
    rows = _rows([(40, ("X2",), 0.9), (40, ("X2", "X3"), 0.1)])
    early = 30 * H4
    assert select_threshold(M1, rows, "high", early, RULES).threshold == 100  # type: ignore[arg-type]
    much_later = (RULES.combos.window_d * 6 + 200) * H4
    assert select_threshold(M1, rows, "high", much_later, RULES).threshold == 100  # type: ignore[arg-type]
    assert select_threshold(M1, rows, "low", FAR // 10, RULES).threshold == 100  # type: ignore[arg-type]


def test_future_verdicts_do_not_change_the_threshold() -> None:
    rows = _rows([(40, ("X2",), 0.5), (40, ("X2", "X3"), 0.25)])
    at = 200 * H4
    late = [sample_row(300 + i, ("X2", "X3")) for i in range(50)]
    assert select_threshold(M1, rows, "high", at, RULES) == (  # type: ignore[arg-type]
        select_threshold(M1, [*rows, *late], "high", at, RULES)  # type: ignore[list-item]
    )


def test_precision_prefers_out_of_sample_rows() -> None:
    fired, pick = ("X2", "X3"), ThresholdPick("M1", 100, 100 * H4)
    inside = [sample_row(i, fired, pivot=True) for i in range(50)]
    outside = [sample_row(200 + i, fired, pivot=i < 10) for i in range(40)]
    got = precision_of(M1, pick, [*inside, *outside], "high", 0.2, FAR, RULES)
    interval = wilson_interval(10, 40)
    assert interval is not None
    assert (got.n, got.hits, got.in_sample) == (40, 10, False)
    assert got.precision == 0.25
    assert got.lift == pytest.approx(1.25)
    assert (got.ci_low, got.ci_high) == interval


def test_precision_falls_back_to_all_rows() -> None:
    fired, pick = ("X2", "X3"), ThresholdPick("M1", 100, 100 * H4)
    inside = [sample_row(i, fired, pivot=i < 25) for i in range(50)]
    outside = [sample_row(200 + i, fired, pivot=False) for i in range(29)]
    got = precision_of(M1, pick, [*inside, *outside], "high", None, FAR, RULES)
    assert (got.n, got.hits, got.in_sample, got.lift) == (79, 25, True, None)
    # 恰好在选定时刻收盘的那一根不算样本外。
    edge = [sample_row(99 + i, fired) for i in range(30)]
    assert precision_of(M1, pick, edge, "high", None, FAR, RULES).in_sample is True


def test_precision_ignores_undecided_unfired_and_later_rows() -> None:
    pick = ThresholdPick("M1", 100, 0)
    rows = [
        sample_row(1, ("X2", "X3")),
        sample_row(2, ("X2",)),
        sample_row(3, ("X2", "X3"), pivot=None),
        sample_row(4, ("X2", "X3"), kind="low"),
        sample_row(50, ("X2", "X3")),
    ]
    got = precision_of(M1, pick, rows, "high", 0.5, 20 * H4, RULES)
    assert (got.n, got.hits) == (1, 1)
    none = precision_of(M2, pick, rows, "high", 0.5, 20 * H4, RULES)
    assert (none.n, none.precision, none.ci_low, none.ci_high, none.lift) == (0, *[None] * 4)
    zero_base = precision_of(M1, pick, rows, "high", 0.0, 20 * H4, RULES)
    assert zero_base.lift is None


def test_rows_confirmed_on_their_own_close_are_not_counted() -> None:
    """收盘时已经确认的拐点不是模型「提前」看出来的：精度与重选阈值都不许用这些行。"""
    fired, pick = ("X2", "X3"), ThresholdPick("M1", 100, 0)
    later = [sample_row(i, fired, pivot=i < 12) for i in range(40)]
    known = [sample_row(100 + i, fired, delay_bars=0) for i in range(20)]
    got = precision_of(M1, pick, [*later, *known], "high", 0.2, FAR, RULES)
    assert got == precision_of(M1, pick, later, "high", 0.2, FAR, RULES)
    assert (got.n, got.hits) == (40, 12)

    lone = [sample_row(200 + i, ("X2",), pivot=i < 20) for i in range(40)]
    boosted = [*later, *lone, *known, *(sample_row(300 + i, fired, delay_bars=0) for i in range(9))]
    assert select_threshold(M1, boosted, "high", FAR // 10, RULES) == (
        select_threshold(M1, [*later, *lone], "high", FAR // 10, RULES)
    )


def test_truncated_rows_give_the_same_precision() -> None:
    rows = [sample_row(i, ("X2", "X3"), pivot=i % 3 == 0, delay_bars=i % 7) for i in range(300)]
    pick = ThresholdPick("M1", 100, 50 * H4)
    for cut in (40, 120, 299):
        t_ms = cut * H4
        seen = [r if (r.decided_ms or 0) <= t_ms else replace(r, is_pivot=None, decided_ms=None)
                for r in rows if r.bar_ms + H4 <= t_ms]  # fmt: skip
        assert precision_of(M1, pick, rows, "high", 0.3, t_ms, RULES) == (
            precision_of(M1, pick, seen, "high", 0.3, t_ms, RULES)
        )
