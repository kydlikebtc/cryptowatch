"""6 因子评分：每个分档的边界值、缺失输入记 0、封顶。"""

import dataclasses

import pytest

from contract import SqueezeRules
from squeeze.scoring import (
    ScoreInput,
    score_all,
    score_f1,
    score_f2,
    score_f3,
    score_f4,
    score_f5,
    score_f6,
)

EMPTY = ScoreInput(has_spot=True)
MAXED = ScoreInput(
    has_spot=False,
    fr_int_h=1,
    oi_m=10.0,
    oi_vol_ratio=0.1,
    doi_24h_pct=90.0,
    doi_48h_pct=10.0,
    funding_pct=-0.2,
    basis_pct=-0.5,
    ls_div=2.0,
    glb_ls=0.8,
    max_3d_30d_pct=120.0,
    dd_7d_pct=-20.0,
)


@pytest.mark.parametrize(
    ("has_spot", "fr_int_h", "expected"),
    [
        (True, None, 0),
        (True, 8, 0),
        (False, None, 20),
        (False, 8, 20),
        (True, 1, 14),
        (True, 4, 12),
        (False, 1, 34),
        (False, 4, 32),
    ],
)
def test_f1(rules: SqueezeRules, has_spot: bool, fr_int_h: int | None, expected: int) -> None:
    assert score_f1(has_spot, fr_int_h, rules.factors.f1).score == expected


@pytest.mark.parametrize(
    ("oi_m", "ratio", "expected"),
    [
        (36.0, 0.1999, 10),
        (36.0, 0.2, 6),
        (36.0, 0.3999, 6),
        (36.0, 0.4, 0),
        (36.01, 0.1, 0),
        (0.0, 0.0, 10),
        (None, 0.1, 0),
        (10.0, None, 0),
    ],
)
def test_f2(rules: SqueezeRules, oi_m: float | None, ratio: float | None, expected: int) -> None:
    assert score_f2(oi_m, ratio, rules.factors.f2).score == expected


@pytest.mark.parametrize(
    ("doi_24h", "doi_48h", "expected"),
    [
        (80.0, None, 26),
        (79.99, None, 20),
        (40.0, None, 20),
        (39.99, None, 14),
        (20.0, None, 14),
        (19.99, None, 6),
        (10.0, None, 6),
        (9.99, None, 0),
        (-50.0, None, 0),
        (5.0, 85.0, 26),
        (45.0, 5.0, 20),
        (None, 45.0, 20),
        (None, None, 0),
    ],
)
def test_f3(
    rules: SqueezeRules, doi_24h: float | None, doi_48h: float | None, expected: int
) -> None:
    assert score_f3(doi_24h, doi_48h, rules.factors.f3).score == expected


@pytest.mark.parametrize(
    ("funding", "basis", "expected"),
    [
        (-0.05, None, 14),
        (-0.0499, None, 8),
        (-0.01, None, 8),
        (-0.0099, None, 6),
        (-0.005, None, 6),
        (-0.0049, None, 0),
        (0.01, None, 0),
        (None, None, 0),
        (None, -0.35, 4),
        (None, -0.349, 0),
        (-0.05, -0.35, 18),
        (0.01, -1.0, 4),
    ],
)
def test_f4(rules: SqueezeRules, funding: float | None, basis: float | None, expected: int) -> None:
    assert score_f4(funding, basis, rules.factors.f4).score == expected


@pytest.mark.parametrize(
    ("ls_div", "glb_ls", "expected"),
    [
        (1.5, 1.2, 8),
        (1.499, 1.2, 6),
        (1.3, 1.2, 6),
        (1.299, 1.2, 0),
        (1.5, 0.9499, 12),
        (1.5, 0.95, 8),
        (1.0, 0.9, 4),
        (None, 0.9, 4),  # 大户多空比缺失不影响「全体多空比偏空」这条独立加分（与 F4 / F6 同口径）
        (None, 0.95, 0),
        (1.5, None, 8),
        (None, None, 0),
    ],
)
def test_f5(rules: SqueezeRules, ls_div: float | None, glb_ls: float | None, expected: int) -> None:
    assert score_f5(ls_div, glb_ls, rules.factors.f5).score == expected


@pytest.mark.parametrize(
    ("max_3d", "dd_7d", "expected"),
    [
        (80.0, None, 10),
        (79.99, None, 6),
        (45.0, None, 6),
        (44.99, None, 0),
        (None, None, 0),
        (None, -10.0, 6),
        (None, -45.0, 6),
        (None, -9.99, 0),
        (None, -45.01, 0),
        (80.0, -20.0, 16),
    ],
)
def test_f6(rules: SqueezeRules, max_3d: float | None, dd_7d: float | None, expected: int) -> None:
    assert score_f6(max_3d, dd_7d, rules.factors.f6).score == expected


def test_missing_inputs_score_zero_and_no_hits(rules: SqueezeRules) -> None:
    result = score_all(EMPTY, rules)
    assert result.total == 0
    assert result.factor_scores.model_dump() == dict.fromkeys(
        ("f1", "f2", "f3", "f4", "f5", "f6"), 0
    )
    assert result.hits == ()


def test_total_is_capped(rules: SqueezeRules) -> None:
    result = score_all(MAXED, rules)
    scores = result.factor_scores
    assert (scores.f1, scores.f2, scores.f3, scores.f4, scores.f5, scores.f6) == (
        34,
        10,
        26,
        18,
        12,
        16,
    )
    assert result.raw_total == 116
    assert result.total == rules.score_cap == 100


def test_total_is_plain_sum_below_cap(rules: SqueezeRules) -> None:
    inp = dataclasses.replace(EMPTY, has_spot=False, funding_pct=-0.02, doi_48h_pct=25.0)
    result = score_all(inp, rules)
    assert result.total == 20 + 8 + 14
    assert [h.code for h in result.hits] == ["f1.no_spot", "f3.doi", "f4.funding"]
    assert [h.value for h in result.hits] == [None, 25.0, -0.02]


def test_hits_carry_factor_and_score(rules: SqueezeRules) -> None:
    hits = score_all(MAXED, rules).hits
    assert [h.code for h in hits] == [
        "f1.no_spot",
        "f1.interval",
        "f2.ratio",
        "f3.doi",
        "f4.funding",
        "f4.basis",
        "f5.ls_div",
        "f5.glb_ls",
        "f6.max_3d",
        "f6.dd_7d",
    ]
    assert sum(h.score for h in hits) == 116
    assert {h.factor for h in hits} == {"f1", "f2", "f3", "f4", "f5", "f6"}
