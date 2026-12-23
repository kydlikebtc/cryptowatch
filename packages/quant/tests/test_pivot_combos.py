"""组合库：组合清单、每周重估的三道门槛、两周防抖、命中列表（规格 6.4）。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from quant.pivots.combos import ComboStat, active_hits, combo_id, combos_of, reestimate
from quant.pivots.conditions import ConditionId
from quant.pivots.truth import PivotKind, PivotRow
from quant.stats.binom import binom_sf
from quant.stats.wilson import wilson_interval

from .pivot_world import H4, MONDAY, RULES, WEEK, condition_values, sample_row

COMBOS = RULES.combos
PAIR: tuple[ConditionId, ...] = ("X2", "X3")
OTHER: tuple[ConditionId, ...] = ("X5", "X6")
LAST = MONDAY // H4 - 10
"""收盘并决出都早于 MONDAY 的最后一根。"""
BOTH: tuple[PivotKind, ...] = ("high", "low")


def _rows(n: int, hits: int, on: tuple[str, ...] = PAIR, *, first: int = 0) -> list[PivotRow]:
    return [sample_row(LAST - first - i, on, pivot=i < hits) for i in range(n)]


def _run(
    rows: list[PivotRow],
    previous: tuple[ComboStat, ...] = (),
    *,
    week_ms: int = MONDAY,
    base: float | None = 0.2,
    combos: tuple[tuple[ConditionId, ...], ...] = (PAIR, OTHER),
) -> dict[str, ComboStat]:
    out = reestimate(rows, previous, week_ms, {"high": base}, combos, COMBOS)
    assert [s.combo_id for s in out] == [combo_id(c) for c in combos]
    return {s.combo_id: s for s in out}


def test_combo_id_is_order_free() -> None:
    assert combo_id(("X11", "X2", "X9")) == combo_id(("X9", "X11", "X2")) == "X2+X9+X11"
    with pytest.raises(ValueError, match="重复"):
        combo_id(("X2", "X2"))
    with pytest.raises(ValueError, match="至少"):
        combo_id(())


def test_combo_list_size_and_order() -> None:
    combos = combos_of(COMBOS, 0)
    assert len(combos) == 36 + 84 == 120
    assert combos[0] == ("X2", "X3")
    assert [len(c) for c in combos] == [2] * 36 + [3] * 84
    assert combos == tuple(sorted(combos, key=lambda c: (len(c), [int(x[1:]) for x in c])))
    assert len(combos_of(COMBOS, 179)) == 120
    grown = combos_of(COMBOS, 180)
    assert len(grown) == 55 + 165
    assert ("X9", "X10", "X11") in grown


def test_statistics_of_one_week() -> None:
    stat = _run(_rows(60, 30))["X2+X3"]
    interval = wilson_interval(30, 60)
    assert interval is not None
    assert (stat.week_ms, stat.kind, stat.n, stat.hits) == (MONDAY, "high", 60, 30)
    assert (stat.precision, stat.lb) == (0.5, interval[0])
    assert stat.lift == pytest.approx(2.5)
    assert stat.p == pytest.approx(binom_sf(30, 60, 0.2))
    assert (stat.qualified, stat.active, stat.streak, stat.activated_ms) == (True, False, 1, None)


def test_a_combo_without_samples_is_null_not_zero() -> None:
    stat = _run(_rows(60, 30))["X5+X6"]
    assert (stat.n, stat.hits, stat.precision, stat.lb, stat.lift, stat.p) == (0, 0, *[None] * 4)
    assert (stat.qualified, stat.streak) == (False, -1)


@pytest.mark.parametrize(
    ("n", "hits", "base", "ok"),
    [
        (30, 20, 0.2, True),
        (29, 29, 0.2, False),  # 样本不够
        (60, 30, 0.29, True),  # 下界约 0.377 = 0.29 × 1.3
        (60, 30, 0.30, False),  # 下界低于 0.39
        (60, 30, None, False),  # 没有基准率
    ],
)
def test_qualification_gates(n: int, hits: int, base: float | None, ok: bool) -> None:
    stat = _run(_rows(n, hits), base=base)["X2+X3"]
    assert stat.qualified is ok
    if base is None:
        assert (stat.lift, stat.p) == (None, None)


def test_fdr_counts_every_combo_of_the_week() -> None:
    # 下界刚好过 1.3 倍、p 约 0.0012：单独检验通过；120 个一起检验时 BH 要求 p ≤ q ÷ 120。
    rows, strict = _rows(400, 126), COMBOS.model_copy(update={"lift_floor": 1.01})
    one = reestimate(rows, (), MONDAY, {"high": 0.25}, (PAIR,), strict)[0]
    assert one.p is not None
    assert one.p > COMBOS.fdr_q / 120
    assert one.qualified is True
    everything = reestimate(rows, (), MONDAY, {"high": 0.25}, combos_of(COMBOS, 0), strict)
    assert next(s for s in everything if s.combo_id == "X2+X3").qualified is False


def test_fdr_pools_both_directions() -> None:
    """120 个见顶组合单独校正能过、与 120 个见底组合合并校正就过不了：当周一共检验了 240 个。"""
    rows, everything = _rows(32, 13), combos_of(COMBOS, 0)
    alone = reestimate(rows, (), MONDAY, {"high": 0.16}, everything, COMBOS)
    pooled = reestimate(rows, (), MONDAY, dict.fromkeys(BOTH, 0.16), everything, COMBOS)
    assert [s.kind for s in pooled] == ["high"] * 120 + ["low"] * 120
    one, both = (next(s for s in out if s.combo_id == "X2+X3") for out in (alone, pooled))
    assert one.p is not None
    assert COMBOS.fdr_q / 240 < one.p < COMBOS.fdr_q / 120
    assert (one.qualified, both.qualified) == (True, False)
    assert replace(one, qualified=False, streak=-1) == both, "除了校正，其余统计不变"


def test_each_direction_keeps_its_own_history() -> None:
    lows = [sample_row(LAST - i, PAIR, pivot=i < 5, kind="low") for i in range(60)]
    base: dict[PivotKind, float | None] = dict.fromkeys(BOTH, 0.2)
    rows = [*_rows(60, 40), *lows]
    first = reestimate(rows, (), MONDAY, base, (PAIR,), COMBOS)
    second = reestimate(rows, first, MONDAY + WEEK, base, (PAIR,), COMBOS)
    assert [(s.kind, s.streak, s.active) for s in second] == [("high", 2, True), ("low", -2, False)]


def test_rows_confirmed_on_their_own_close_are_not_counted() -> None:
    known = [sample_row(LAST - 100 - i, PAIR, delay_bars=0) for i in range(30)]
    assert _run([*_rows(40, 20), *known]) == _run(_rows(40, 20))


def test_rows_with_missing_conditions_stay_out() -> None:
    blind = [sample_row(LAST - 100 - i, ("X2",), pivot=False, missing=("X3",)) for i in range(50)]
    assert _run([*_rows(40, 30), *blind])["X2+X3"].n == 40


def test_only_decided_rows_inside_the_window_count() -> None:
    late = [sample_row(LAST + 50 + i, PAIR) for i in range(10)]
    old = [sample_row(LAST - COMBOS.window_d * 6 - 50 - i, PAIR) for i in range(10)]
    undecided = [sample_row(LAST - 200 - i, PAIR, pivot=None) for i in range(10)]
    other_side = [sample_row(LAST - 300 - i, PAIR, kind="low") for i in range(10)]
    base = _rows(40, 20)
    assert _run([*base, *late, *old, *undecided, *other_side]) == _run(base)


def _weeks(verdicts: str) -> list[ComboStat]:
    """按周推进：`+` 表示当周达标，`-` 不达标。"""
    previous: tuple[ComboStat, ...] = ()
    out = []
    for i, mark in enumerate(verdicts):
        week_ms = MONDAY + i * WEEK
        hits = 40 if mark == "+" else 5
        rows = [sample_row(week_ms // H4 - 10 - k, PAIR, pivot=k < hits) for k in range(60)]
        previous = reestimate(rows, previous, week_ms, {"high": 0.2}, (PAIR,), COMBOS)
        out.append(previous[0])
    return out


def test_two_week_debounce() -> None:
    weeks = _weeks("+-++-+--+")
    assert [w.streak for w in weeks] == [1, -1, 1, 2, -1, 1, -1, -2, 1]
    assert [w.active for w in weeks] == [
        False, False, False, True, True, True, True, False, False,
    ]  # fmt: skip
    on = MONDAY + 3 * WEEK
    assert [w.activated_ms for w in weeks] == [None, None, None, on, on, on, on, None, None]


def test_previous_week_must_be_adjacent_and_same_side() -> None:
    first = tuple(_run(_rows(40, 30)).values())
    with pytest.raises(ValueError, match="上一周"):
        _run(_rows(40, 30), first, week_ms=MONDAY + 2 * WEEK)
    flipped = tuple(replace(s, kind="low") for s in first)
    with pytest.raises(ValueError, match="方向"):
        _run(_rows(40, 30), flipped, week_ms=MONDAY + WEEK)
    with pytest.raises(ValueError, match="周一"):
        _run([], week_ms=MONDAY + H4)


def test_new_combos_start_from_scratch() -> None:
    first = tuple(_run(_rows(40, 30), combos=(PAIR,)).values())
    second = _run(_rows(40, 30), first, week_ms=MONDAY + WEEK)
    assert second["X2+X3"].active is True
    assert second["X5+X6"].streak == -1


def _stat(name: str, lb: float, *, active: bool = True) -> ComboStat:
    return ComboStat(MONDAY, name, "high", 50, 20, 0.4, lb, 1.5, 0.001, True, active, 3, MONDAY)


def test_active_hits_sorted_by_lower_bound() -> None:
    stats = [_stat("X2+X3", 0.3), _stat("X2+X5", 0.4), _stat("X3+X5", 0.3), _stat("X2+X8", 0.9),
             _stat("X3+X5+X2", 0.99, active=False)]  # fmt: skip
    now = condition_values(("X2", "X3", "X5"), ("X8",))
    assert [s.combo_id for s in active_hits(now, stats, 5)] == ["X2+X5", "X2+X3", "X3+X5"]
    assert [s.combo_id for s in active_hits(now, stats, 1)] == ["X2+X5"]
    assert active_hits(condition_values(("X2", "X3"), gate=False), stats, 5) == ()
    with pytest.raises(ValueError, match="limit"):
        active_hits(now, stats, -1)
