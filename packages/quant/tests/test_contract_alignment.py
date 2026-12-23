"""quant 与 contract 的对齐：两边各自声明的枚举、因子元数据与样例必须一致。"""

import math
import typing

import pytest

from contract import (
    MAX_STATS_ROWS,
    SAMPLE_MIN_N,
    SAMPLE_OK_N,
    SUSPECT_MODEL_IDS,
    FactorFamily,
    FactorHistory,
    FactorParity,
    FactorReason,
    SampleTag,
    ScoreBand,
    ScoreStatus,
    sample_tag_of,
)
from contract.samples import (
    build_pivots_p4_block,
    build_score_block,
    build_sentinel_stats_block,
)
from contract.samples.score_data import CATEGORY_POINTS, UNLICENSED, WEIGHTS
from quant import outcomes
from quant.factors import spec
from quant.factors.spec import FactorSpec, load_factor_set
from quant.outcomes import load_outcome_rules, sample_tag
from quant.pivots.models import load_pivot_rules
from quant.scorer import model as scorer_model

from .scorer_sample import CAT_MAPS, CORE, SATELLITE


def _literal(alias: object) -> tuple[object, ...]:
    value = getattr(alias, "__value__", alias)
    return typing.get_args(value)


@pytest.mark.parametrize(
    ("quant_alias", "contract_alias"),
    [
        (scorer_model.BandCode, ScoreBand),
        (scorer_model.ScorerStatus, ScoreStatus),
        (spec.Reason, FactorReason),
        (spec.Family, FactorFamily),
        (spec.HistoryClass, FactorHistory),
        (spec.Parity, FactorParity),
        (outcomes.SampleTag, SampleTag),
    ],
)
def test_enumerations_match(quant_alias: object, contract_alias: object) -> None:
    assert _literal(quant_alias)
    assert set(_literal(quant_alias)) == set(_literal(contract_alias))


def test_sample_tag_thresholds_match() -> None:
    rules = load_outcome_rules()
    assert (rules.min_n, rules.ok_n, rules.max_rows) == (SAMPLE_MIN_N, SAMPLE_OK_N, MAX_STATS_ROWS)
    for filled in (0, 29, 30, 99, 100, 5000):
        assert sample_tag(filled, rules) == sample_tag_of(filled)
    stats = build_sentinel_stats_block()
    assert (stats.rule_version, stats.windows_h) == (rules.rule_version, rules.windows_h)


def test_score_sample_rows_follow_the_factor_file() -> None:
    factors = load_factor_set()
    block = build_score_block()
    assert block.factor_set_version == factors.factor_set_version
    assert [row.id for row in block.factors] == list(factors.ids)
    for row, item in zip(block.factors, factors.factors, strict=True):
        assert (row.family, row.label, row.history_class, row.parity, row.raw_unit) == (
            item.family, item.label, item.history_class, item.parity, item.raw_unit,
        ), row.id  # fmt: skip
        if row.weight:
            assert row.sign == item.prior_sign, "先验等权版的方向必须等于先验方向"
        else:
            assert row.sign == item.prior_sign
        assert (row.id in UNLICENSED) == (item.license_cleared is False)
        if row.cat is not None:
            assert row.cat in (item.categories or ())


def test_score_sample_weights_are_the_prior_table() -> None:
    expected = {
        **{k: (w, s, "core") for k, (w, s) in CORE.items()},
        **{k: (w, s, "satellite") for k, (w, s) in SATELLITE.items()},
    }
    assert expected == WEIGHTS
    cats = {row.id: row.cat for row in build_score_block().factors if row.id in CATEGORY_POINTS}
    assert {k: CAT_MAPS[k][cat] for k, cat in cats.items() if cat} == CATEGORY_POINTS


def _expected_norm(raw: float, item: FactorSpec) -> float | None:
    norm = item.norm
    if norm.method == "z_given":
        return max(-norm.clip, min(norm.clip, raw)) / norm.clip
    if norm.method == "pct_given":
        return raw / 50 - 1
    if norm.method == "log_ratio":
        return max(-1.0, min(1.0, math.log(raw) / math.log(norm.cap)))
    if norm.method == "linear_clip" and norm.scale is not None:
        return max(-1.0, min(1.0, raw / norm.scale))
    return None


def test_score_sample_norms_follow_the_declared_method() -> None:
    """不需要基线的标准化方法可以直接核对样例数值。"""
    checked = 0
    for row, item in zip(build_score_block().factors, load_factor_set().factors, strict=True):
        if row.raw is None or row.norm is None:
            continue
        expected = _expected_norm(row.raw, item)
        if expected is not None:
            assert row.norm == pytest.approx(expected, abs=2e-3), row.id
            checked += 1
    assert checked >= 20


def test_suspect_sample_follows_the_pivot_model_file() -> None:
    rules = load_pivot_rules()
    suspected = build_pivots_p4_block().suspected
    labels: dict[str, str] = {c.id: c.label for c in rules.conditions}
    assert suspected.rule_version == rules.rule_version
    assert tuple(m.id for m in rules.models) == SUSPECT_MODEL_IDS
    for model, item in zip(suspected.models, rules.models, strict=True):
        assert (model.label, model.threshold) == (item.label, item.threshold)
        points = {str(key): value for key, value in item.points.items()}
        assert [f.id for f in model.features] == list(points)
        assert all(f.label == labels[f.id] for f in model.features)
        hits = sum(points[f.id] for f in model.features if f.hit)
        assert model.score == min(100, hits)
    assert suspected.combos is not None
    assert suspected.combos.total == 2 * 120, "9 个条件取 2 或 3 个，两个方向"
