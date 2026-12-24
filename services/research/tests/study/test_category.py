"""类别因子一族与归级核对：另立一族、检得出真信号、噪声不超报、归级只看口径与时长。"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from quant.factors.panel import PanelRow
from quant.factors.spec import FactorValue, load_factor_set, load_factor_set_version
from quant.series import DAY_MS
from research.commands import StudyFactorsArgs
from research.errors import StudyError
from research.study._category import (
    CategoryTest,
    category_family,
    category_maps,
    family_body,
    mapped_norms,
)
from research.study._evidence import mapped_tests
from research.study._grading import grade_factors, grading_body
from research.study._inference import group_test, ic_test
from research.study._rules import study_rules
from research.study.factors import run_study_factors

from . import study_world as w
from .synthetic import STEP, T0, autoregressive, cell, label, overlapping_returns

V1, V2 = load_factor_set(), load_factor_set_version("factors-v2")
RULES = study_rules()
MAPS = category_maps(V2)


def _cat(factor_id: str, ts_ms: int, text: str | None) -> FactorValue:
    return FactorValue(factor_id, 1, ts_ms, True, None, text, None, 1.0, 0, 0.0,
                       "no_data" if text is None else None, ts_ms)  # fmt: skip


def _rows(columns: Mapping[str, Sequence[str | None]]) -> list[PanelRow]:
    n = len(next(iter(columns.values())))
    return [
        PanelRow("BTC", T0 + i * STEP, True, "factors-v2",
                 tuple(_cat(k, T0 + i * STEP, column[i]) for k, column in columns.items()))
        for i in range(n)
    ]  # fmt: skip


def _family(
    columns: Mapping[str, Sequence[str | None]], rets: Sequence[float], window_h: int = 24
) -> tuple[CategoryTest, ...]:
    labels = {T0 + i * STEP: label(T0 + i * STEP, ret, window_h) for i, ret in enumerate(rets)}
    return category_family(_rows(columns), {window_h: labels}, V2, MAPS, RULES)


# ---------------------------------------------------------------- 均值差检验
def test_group_difference_matches_plain_averages() -> None:
    member = [i % 3 == 0 for i in range(300)]
    rets = [2.0 + i % 5 if yes else float(i % 7) for i, yes in enumerate(member)]
    got = group_test(member, rets, 4, min_n_eff=30)
    inside = [r for r, yes in zip(rets, member, strict=True) if yes]
    assert got.n == len(inside) == 100
    assert got.n_eff == 100, "两边里样本少的那一边"
    assert got.mean == pytest.approx(sum(inside) / 100)
    assert got.edge == pytest.approx(sum(inside) / 100 - sum(rets) / 300)
    assert got.t_adj is not None
    assert got.edge is not None
    assert got.t_adj * got.edge > 0, "t 的符号与差的符号一致"


def test_group_test_keeps_its_nominal_size_on_overlapping_noise() -> None:
    """成片出现的类别 + 重叠收益：名义 5% 的误报不能明显超标。"""
    hits, trials = 0, 300
    for seed in range(trials):
        rng = random.Random(seed)  # noqa: S311
        member = [v > 0 for v in autoregressive(rng, 900, 0.95)]
        got = group_test(member, overlapping_returns(rng, 900, 6), 24, min_n_eff=30)
        hits += got.p is not None and got.p < 0.05
    assert hits / trials < 0.09


def test_group_test_gives_no_verdict_without_enough_of_either_side() -> None:
    rets = [math.sin(i) for i in range(200)]
    assert group_test([False] * 200, rets, 4, min_n_eff=30).mean is None
    everything = group_test([True] * 200, rets, 4, min_n_eff=30)
    assert (everything.n, everything.p, everything.n_eff) == (200, None, 0)
    at = [i < 30 for i in range(200)]
    assert group_test(at, rets, 4, min_n_eff=30).p is not None, "刚好 30 个就检验"
    assert group_test(at, rets, 4, min_n_eff=30.5).p is None
    with pytest.raises(ValueError, match="长度不同"):
        group_test([True], rets, 4, min_n_eff=1)


# ---------------------------------------------------------------- 类别族
def test_mapped_categories_use_the_scores_from_the_scorer() -> None:
    rng = random.Random(1)  # noqa: S311
    cats = [rng.choice(["above", "inside", "below"]) for _ in range(1200)]
    score = MAPS["S_va_pos"]
    rets = [score[c] + rng.gauss(0, 1) for c in cats]
    (got,) = (t for t in _family({"S_va_pos": cats}, rets, 4) if t.factor_id == "S_va_pos")
    assert (got.method, got.category, got.n) == ("mapped_ic", None, 1200)
    assert got.ic == ic_test([score[c] for c in cats], rets, 4, min_n_eff=30).ic
    assert got.fdr_pass
    assert got.ic is not None
    assert got.ic > 0.3


def test_evidence_uses_the_q_of_the_whole_category_family() -> None:
    """有映射的因子进证据文件时，q 要连没有映射的逐类检验一起校正，不能只在自己人里排。"""
    rng = random.Random(7)  # noqa: S311
    cats = {
        "S_va_pos": [rng.choice(["above", "inside", "below"]) for _ in range(1200)],
        "S_breakout_state": [
            rng.choice(["up.hot.golden.active", "down.hot.golden.failed", "none"])
            for _ in range(1200)
        ],
    }
    score = MAPS["S_va_pos"]
    rets = [0.12 * score[c] + rng.gauss(0, 1) for c in cats["S_va_pos"]]
    rows = _rows(cats)
    labels = {4: {T0 + i * STEP: label(T0 + i * STEP, ret, 4) for i, ret in enumerate(rets)}}
    columns = {"S_va_pos": mapped_norms("S_va_pos", rows, score)}
    (got,), tested = mapped_tests(columns, rows, labels, V2, MAPS, (), RULES)
    family = category_family(rows, labels, V2, MAPS, RULES)
    (mine,) = (t for t in family if t.factor_id == "S_va_pos")
    assert got.result.p == mine.p
    assert got.q == mine.q
    assert got.q is not None
    assert got.result.p is not None
    assert got.q > got.result.p, "只和自己校正的话，一个假设的 q 就等于 p"
    assert tested == sum(t.p is not None for t in family) == 4


def test_breakout_states_are_merged_to_direction_and_failure() -> None:
    texts = ["up.hot.golden.active", "up.cold.fast.active", "down.hot.golden.failed", "none"]
    cats = [texts[i % 4] for i in range(1200)]
    rng = random.Random(2)  # noqa: S311
    rets = [(1.0 if c.startswith("up") else 0.0) + rng.gauss(0, 1) for c in cats]
    found = {t.category: t for t in _family({"S_breakout_state": cats}, rets, 4) if t.n}
    assert set(found) == {"none", "up.active", "down.failed"}
    assert found["up.active"].n == 600
    assert found["up.active"].fdr_pass
    assert found["up.active"].edge_pct == pytest.approx(0.5, abs=0.15)


def test_rare_categories_are_listed_without_a_verdict() -> None:
    cats: list[str | None] = ["expansion" if i % 100 else "target" for i in range(600)]
    found = _family({"S_wave_phase": cats}, [math.sin(i) for i in range(600)], 4)
    tests = {t.category: t for t in found if t.factor_id == "S_wave_phase"}
    assert tests["target"].n == 6
    assert (tests["target"].p, tests["target"].q, tests["target"].fdr_pass) == (None, None, False)
    body = family_body(found, RULES)
    assert body["n_hypotheses"] == sum(t.p is not None for t in found)
    assert len(body["tests"]) == len(found)


def test_no_data_means_no_test_not_a_zero() -> None:
    found = _family({"S_va_pos": [None] * 100}, [1.0] * 100, 4)
    assert all(t.p is None and t.ic is None and t.n == 0 for t in found)


def test_maps_come_from_the_scorer_bound_to_the_factor_set() -> None:
    assert category_maps(V1) == MAPS, "两版评分的映射相同"
    assert set(MAPS) == {"P_oi_px_quadrant", "S_va_pos"}
    with pytest.raises(StudyError, match="类别映射"):
        category_maps(V1.model_copy(update={"factor_set_version": "factors-v7"}))


def test_categories_never_raise_the_bar_for_the_numeric_family(tmp_path: Path) -> None:
    """面板里多了类别因子，数值因子那一族的假设个数与每个 q 都不变。"""
    bars = w.market()
    plain = w.panel(bars)
    rng = random.Random(9)  # noqa: S311
    extra = [
        replace(row, values=(*row.values, _cat("S_wave_phase", row.ts_ms,
                                                rng.choice(["expansion", "target"]))))
        for row in plain
    ]  # fmt: skip
    found = []
    for name, rows in (("a", plain), ("b", extra)):
        ctx = w.context(w.build_file(tmp_path / f"{name}.db", bars, rows), tmp_path / name)
        run_study_factors(ctx, StudyFactorsArgs(w.PANEL_ID, (4, 24), unseal_holdout=False))
        found += w.reports(ctx, "factors")
    before, after = (report["segments"]["dev"] for report in found)
    assert after["studies"] == before["studies"]
    assert after["n_hypotheses"] == before["n_hypotheses"]
    assert (before["category_family"]["n_hypotheses"], after["category_family"]["n_hypotheses"]) \
        == (0, 4)  # fmt: skip
    assert found[1]["head"]["n_hypotheses"] == after["n_hypotheses"] + 4, "首页写两族合计"


# ---------------------------------------------------------------- 归级核对
def _span(factor_id: str, days: float) -> list[PanelRow]:
    """某因子只在首末两格有值，相隔 `days` 天；中间一格没有值。"""
    stamps = (T0, T0 + STEP, T0 + round(days * DAY_MS))
    return [
        PanelRow("BTC", ts, True, "factors-v2",
                 (cell(factor_id, ts, None if ts == stamps[1] else 0.5),))
        for ts in stamps
    ]  # fmt: skip


@pytest.mark.parametrize(("days", "expected"), [(730, "A"), (729.5, "B")])
def test_grading_needs_two_years_of_the_same_definition(days: float, expected: str) -> None:
    grades = {g.factor_id: g for g in grade_factors(_span("P_oi_chg_4h", days), V2, RULES)}
    got = grades["P_oi_chg_4h"]
    assert (got.history_days, got.expected, got.actual) == (days, expected, "A")
    assert grades["S_pivot_leg"].history_days is None


def test_grading_ignores_proxies_and_keeps_the_original_grade() -> None:
    funding = {g.factor_id: g for g in grade_factors(_span("P_funding_8h", 900), V2, RULES)}
    assert not funding["P_funding_8h"].rule_applies
    assert funding["P_funding_8h"].expected == "A", "第 1 版已是 A 级的代理口径只升不降"
    spread = {g.factor_id: g for g in grade_factors(_span("P_funding_disp", 900), V2, RULES)}
    assert (spread["P_funding_disp"].expected, spread["P_funding_disp"].actual) == ("B", "B")


def test_grading_report_names_every_mismatch() -> None:
    grades = grade_factors(_span("P_oi_chg_4h", 900), V1, RULES)
    body = grading_body(grades, RULES)
    assert body["mismatched"] == ["P_oi_chg_4h"], "第 1 版还没有按规则归级"
    assert "看过一部分开发区结果之后" in body["disclosure"]
