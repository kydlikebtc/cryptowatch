"""打分：公式、覆盖率门槛、分档边界、拥挤冲突、披露句，以及正式的 `scorer_v0_1.json`。"""

from __future__ import annotations

import json
import math
import random
from collections.abc import Mapping
from typing import Any

import pytest

from quant.factors.panel import PanelRow
from quant.factors.spec import FactorSet, FactorSpec, FactorValue, load_factor_set
from quant.rules import config_hash, read_rules
from quant.scorer.model import LoadedScorer, load_scorer, parse_scorer
from quant.scorer.score import (
    ScoreResult,
    band_of,
    disclosure_notes,
    score_row,
    top_contributions,
)
from quant.series import HOUR_MS

from .scorer_sample import CAT_MAPS, CORE, SATELLITE, provenance_dict, scorer_dict

T = 1_000 * 4 * HOUR_MS
WEIGHTS = {**CORE, **SATELLITE}
UNLICENSED = "E_stable_chg_7d"
FACTORS = load_factor_set()
SCORER = parse_scorer(scorer_dict(), FACTORS, name="样例")
_RAW = read_rules("factors_v1.json")
CLEARED = FactorSet.model_validate(
    {**_RAW, "factors": [{**f, "license_cleared": True} for f in _RAW["factors"]]}
)
"""许可全部放行的因子集：覆盖率可以到 100%。"""

type Reading = float | str | None
"""一个因子在测试行里的取值：数值 = norm，文本 = 类别，None = 缺数据。"""


def _value(spec: FactorSpec, reading: Reading, ts_ms: int) -> FactorValue:
    numeric = isinstance(reading, float)
    return FactorValue(
        factor_id=spec.id, version=spec.version, ts_ms=ts_ms, official=ts_ms % (4 * HOUR_MS) == 0,
        raw=1.0 if numeric else None, cat=reading if isinstance(reading, str) else None,
        norm=reading if isinstance(reading, float) else None,
        coverage=None if reading is None else 1.0, baseline_n=0, seed_share=0.0,
        reason="no_data" if reading is None else None, as_of_ms=None if reading is None else ts_ms,
    )  # fmt: skip


def row_of(
    readings: Mapping[str, Reading], *, ts_ms: int = T, factors: FactorSet = FACTORS
) -> PanelRow:
    """一行面板；没提到的因子一律缺数据。"""
    values = tuple(_value(s, readings.get(s.id), ts_ms) for s in factors.factors)
    official = ts_ms % (4 * HOUR_MS) == 0
    return PanelRow("BTC", ts_ms, official, factors.factor_set_version, values)


def bullish(norm: float = 1.0) -> dict[str, Reading]:
    """每个计分因子都给满分的偏多读数（先验为负的因子取负值）。"""
    numeric: dict[str, Reading] = {k: s * norm for k, (_, s) in WEIGHTS.items()}
    return {**numeric, "P_oi_px_quadrant": "open_long", "S_va_pos": "above"}


def mirror(readings: Mapping[str, Reading]) -> dict[str, Reading]:
    """多空镜像。"""
    flip = {"open_long": "open_short", "open_short": "open_long", "above": "below",
            "below": "above", "inside": "inside", "unknown": "unknown"}  # fmt: skip
    return {k: -v if isinstance(v, float) else flip[v] if v else None for k, v in readings.items()}


def scorer_of(**overrides: Any) -> LoadedScorer:
    return parse_scorer(scorer_dict(**overrides), FACTORS, name="改过的样例")


def score(readings: Mapping[str, Reading], scorer: LoadedScorer = SCORER) -> ScoreResult:
    return score_row(row_of(readings), scorer, FACTORS)


def points(result: ScoreResult) -> dict[str, float | None]:
    return {item.factor_id: item.points for item in result.contributions}


# ---------------------------------------------------------------- 公式
def test_all_factors_at_full_strength_score_one_hundred() -> None:
    result = score(bullish())
    assert (result.score, result.band) == (100, "strong_bull")
    assert result.coverage == 0.96  # 稳定币市值许可未清，它的 4 分权重按缺失处理
    assert result.core_coverage == 76 / 80
    assert (result.n_used, result.n_total) == (18, 19)
    assert points(result)["P_funding_8h"] == 10.0  # 费率越低越偏多：−1 × −1
    assert (result.ts_ms, result.official, result.factor_set_version) == (T, True, "factors-v1")
    assert (result.scorer_version, result.config_hash) == ("scorer_v0_1", SCORER.config_hash)


@pytest.mark.parametrize(
    ("norm", "expected"),
    [(0.32, 0.0), (0.33, 5.0), (0.66, 5.0), (0.67, 10.0), (1.0, 10.0),
     (-0.32, 0.0), (-0.33, -5.0), (-0.67, -10.0), (0.0, 0.0)],
)  # fmt: skip
def test_points_follow_the_tiers(norm: float, expected: float) -> None:
    got = points(score({**bullish(), "F_zspot_24h": norm}))["F_zspot_24h"]
    assert got == expected
    assert math.copysign(1, got or 0.0) == (1 if expected >= 0 else -1)  # 不出现 −0.0


@pytest.mark.parametrize(
    ("cat", "expected"),
    [("open_long", 4.0), ("close_short", 2.0), ("close_long", -2.0), ("open_short", -4.0),
     ("unknown", 0.0)],
)  # fmt: skip
def test_category_points_come_from_the_map(cat: str, expected: float) -> None:
    assert points(score({**bullish(), "P_oi_px_quadrant": cat}))["P_oi_px_quadrant"] == expected


def test_score_is_the_weighted_sum_over_the_remaining_weight() -> None:
    readings = {**bullish(), "F_zspot_24h": None, "O_maxpain_pull": None, "S_ma55_dist": -0.5}
    result = score(readings)
    used = 100 - 4 - 10 - 3
    assert result.coverage == used / 100
    assert result.score == round(100 * (used - 10 - 5) / used)
    excluded = {c.factor_id: c.excluded for c in result.contributions if c.excluded}
    assert excluded == {"F_zspot_24h": "missing", "O_maxpain_pull": "missing",
                        UNLICENSED: "unlicensed"}  # fmt: skip
    assert points(result)["F_zspot_24h"] is None  # 缺数据不是 0 分


def test_unlicensed_factor_never_counts_even_with_a_reading() -> None:
    strong, weak = score({**bullish(), UNLICENSED: 1.0}), score({**bullish(), UNLICENSED: -1.0})
    assert strong.score == weak.score == 100
    item = next(c for c in strong.contributions if c.factor_id == UNLICENSED)
    assert (item.norm, item.points, item.excluded) == (1.0, None, "unlicensed")
    assert score_row(row_of(bullish(), factors=CLEARED), SCORER, CLEARED).coverage == 1.0


def test_contributions_keep_the_order_of_the_rules_and_skip_zero_weights() -> None:
    data = scorer_dict()
    watched = {"factor": "P_trap_net", "weight": 0, "sign": 1, "layer": "satellite"}
    scorer = parse_scorer({**data, "weights": [watched, *data["weights"]]}, FACTORS, name="观察")
    result = score(bullish(), scorer)
    assert [c.factor_id for c in result.contributions] == list(WEIGHTS)
    assert result.n_total == 19


@pytest.mark.parametrize(("half", "expected"), [(1, 3), (-1, -3)])
def test_halves_round_away_from_zero_on_both_sides(half: int, expected: int) -> None:
    # 只有一个 5 分的因子得一半：100 × 2.5 ÷ 100 = 2.5
    flat: dict[str, Reading] = dict.fromkeys(WEIGHTS, 0.0)
    readings = {**flat, "P_oi_px_quadrant": "unknown", "S_va_pos": "inside",
                "S_mom_24h": 0.5 * half}  # fmt: skip
    assert score_row(row_of(readings, factors=CLEARED), SCORER, CLEARED).score == expected


def test_scores_are_symmetric_bounded_and_deterministic() -> None:
    rng = random.Random(7)  # noqa: S311 - 造测试数据，不是加密用途
    for _ in range(200):
        readings: dict[str, Reading] = {k: rng.uniform(-1, 1) for k in WEIGHTS}
        readings["P_oi_px_quadrant"] = rng.choice(["open_long", "open_short", "unknown"])
        readings["S_va_pos"] = rng.choice(["above", "inside", "below"])
        result, opposite = score(readings), score(mirror(readings))
        assert result.score is not None
        assert opposite.score is not None
        assert -100 <= result.score <= 100
        assert opposite.score == -result.score
        assert score(readings) == result


# ---------------------------------------------------------------- 覆盖率门槛
def _keep(weight: int) -> dict[str, Reading]:
    """只留下合计恰好 `weight` 分的因子。"""
    kept: dict[str, Reading] = {}
    left = weight
    for factor_id, reading in bullish().items():
        size = WEIGHTS[factor_id][0]
        if factor_id != UNLICENSED and size <= left:
            kept, left = {**kept, factor_id: reading}, left - size
    assert left == 0
    return kept


def test_below_the_coverage_floor_there_is_no_score() -> None:
    result = score(_keep(59))
    assert result.coverage == 0.59
    assert (result.score, result.band) == (None, None)
    assert (result.conflict.active, result.conflict.reason) == (False, None)
    assert any(c.points for c in result.contributions)  # 逐因子得分照常留底


def test_exactly_at_the_floor_counts() -> None:
    result = score(_keep(60))
    assert (result.coverage, result.score) == (0.6, 100)


def test_nothing_at_all_is_null_not_zero() -> None:
    result = score({})
    assert (result.score, result.band, result.coverage, result.core_coverage) == (None, None, 0, 0)
    assert (result.n_used, result.n_total) == (0, 19)
    assert top_contributions(result, 5) == ()


def test_core_coverage_without_a_core_layer_is_zero() -> None:
    data = scorer_dict(caps={"single": 20, "family": 40, "satellite_each": 20,
                             "satellite_total": 100})  # fmt: skip
    weights = [{**w, "layer": "satellite"} for w in data["weights"]]
    scorer = parse_scorer({**data, "weights": weights}, FACTORS, name="没有核心层")
    result = score(bullish(), scorer)
    assert (result.core_coverage, result.score) == (0.0, 100)


# ---------------------------------------------------------------- 分档
@pytest.mark.parametrize(
    ("value", "code"),
    [(-100, "strong_bear"), (-51, "strong_bear"), (-50, "strong_bear"), (-49, "bear"),
     (-16, "bear"), (-15, "bear"), (-14, "neutral"), (0, "neutral"), (14, "neutral"),
     (15, "bull"), (16, "bull"), (49, "bull"), (50, "strong_bull"), (100, "strong_bull")],
)  # fmt: skip
def test_band_edges(value: int, code: str) -> None:
    assert band_of(value, SCORER.rules.bands).code == code


@pytest.mark.parametrize("value", [-101, 101])
def test_scores_outside_the_scale_are_an_error(value: int) -> None:
    with pytest.raises(ValueError, match=str(value)):
        band_of(value, SCORER.rules.bands)


# ---------------------------------------------------------------- 拥挤冲突
def _leaning(direction: int, funding: float | None) -> ScoreResult:
    readings = bullish() if direction > 0 else mirror(bullish())
    return score({**readings, "P_funding_8h": funding})


@pytest.mark.parametrize(
    ("direction", "funding", "active"),
    [(1, 0.8, True), (1, 1.0, True), (1, 0.79, False), (1, -1.0, False),
     (-1, -0.8, True), (-1, -1.0, True), (-1, -0.79, False), (-1, 1.0, False),
     (1, None, False), (-1, None, False)],
)  # fmt: skip
def test_conflict_needs_a_lean_and_an_extreme_on_the_same_side(
    direction: int, funding: float | None, active: bool
) -> None:
    result = _leaning(direction, funding)
    assert result.band == ("strong_bull" if direction > 0 else "strong_bear")
    assert result.conflict.active is active
    assert (result.conflict.reason is not None) is active


def test_conflict_reason_names_the_factor_and_its_percentile() -> None:
    reason = _leaning(1, 0.9).conflict.reason
    assert reason is not None
    assert "资金费率（加权）" in reason
    assert "95" in reason
    assert "偏多" in reason
    bearish = _leaning(-1, -0.9).conflict.reason
    assert bearish is not None
    assert "偏空" in bearish


def test_conflict_never_moves_the_score_and_neutral_never_conflicts() -> None:
    crowded, calm = _leaning(1, 0.9), _leaning(1, 0.7)
    assert crowded.score == calm.score  # 同一得分档，只差冲突标记
    assert (crowded.conflict.active, calm.conflict.active) == (True, False)
    flat: dict[str, Reading] = dict.fromkeys(WEIGHTS, 0.0)
    readings = {**flat, "P_oi_px_quadrant": "unknown", "S_va_pos": "inside", "P_funding_8h": 1.0}
    neutral = score(readings)
    assert (neutral.band, neutral.conflict.active) == ("neutral", False)


# ---------------------------------------------------------------- 贡献排序
def test_top_contributions_rank_by_size_and_drop_zeros() -> None:
    readings: dict[str, Reading] = {
        **dict.fromkeys(WEIGHTS, 0.0), "P_oi_px_quadrant": "unknown", "S_va_pos": "below",
        "S_ma55_dist": -1.0, "F_zspot_24h": 0.7, "F_zperp_24h": 0.5,
    }  # fmt: skip
    result = score(readings)
    ranked = [(c.factor_id, c.points) for c in top_contributions(result, 5)]
    assert ranked == [("F_zspot_24h", 10.0), ("S_ma55_dist", -10.0), ("F_zperp_24h", 3.0),
                      ("S_va_pos", -3.0)]  # fmt: skip  # 同值按规则文件顺序
    assert [c.factor_id for c in top_contributions(result, 1)] == ["F_zspot_24h"]


# ---------------------------------------------------------------- 输入对不上
def test_mismatched_inputs_are_rejected() -> None:
    row = row_of(bullish())
    other = PanelRow(row.symbol, row.ts_ms, row.official, "factors-v2", row.values)
    with pytest.raises(ValueError, match="factors-v2"):
        score_row(other, SCORER, FACTORS)
    short = PanelRow(row.symbol, row.ts_ms, row.official, "factors-v1", row.values[1:])
    with pytest.raises(ValueError, match="F_zperp_24h"):
        score_row(short, SCORER, FACTORS)
    with pytest.raises(ValueError, match="sideways"):
        score({**bullish(), "S_va_pos": "sideways"})


# ---------------------------------------------------------------- 披露句
def test_notes_follow_what_is_actually_scored() -> None:
    assert disclosure_notes(SCORER, FACTORS, has_shadow=False) == ("甲", "丙", "丁")
    assert disclosure_notes(SCORER, FACTORS, has_shadow=True) == ("甲", "乙", "丙", "丁")
    data = scorer_dict(provenance=provenance_dict())
    clean = [
        {"factor": "F_zspot_24h", "weight": 20, "sign": 1, "layer": "core"},
        {"factor": "F_zperp_24h", "weight": 20, "sign": 1, "layer": "core"},
        {"factor": "S_ma55_dist", "weight": 20, "sign": 1, "layer": "core"},
        {"factor": "S_mom_24h", "weight": 20, "sign": 1, "layer": "core"},
        {"factor": "P_basis_z30", "weight": 20, "sign": -1, "layer": "core"},
        {"factor": "P_funding_8h", "weight": 0, "sign": -1, "layer": "core"},
        {"factor": UNLICENSED, "weight": 0, "sign": 1, "layer": "core"},
    ]
    scorer = parse_scorer({**data, "weights": clean}, FACTORS, name="只用干净因子")
    assert disclosure_notes(scorer, FACTORS, has_shadow=False) == ("甲",)


# ---------------------------------------------------------------- 正式规则文件
def test_the_packaged_rules_are_the_prior_table_of_the_spec() -> None:
    loaded = load_scorer("scorer_v0_1", FACTORS)
    rules = loaded.rules
    assert (rules.status, rules.provenance, rules.target_h, rules.min_coverage) == (
        "experimental", None, 24, 0.6,
    )  # fmt: skip
    got = {w.factor: (w.weight, w.sign) for w in rules.weights}
    assert got == WEIGHTS
    assert {w.factor for w in rules.weights if w.layer == "core"} == set(CORE)
    assert {w.factor: w.cat_map for w in rules.weights if w.cat_map} == CAT_MAPS
    core: dict[str, int] = {}
    for item in rules.weights:
        if item.layer == "core":
            core[item.factor[0]] = core.get(item.factor[0], 0) + item.weight
    assert core == {"F": 40, "P": 16, "S": 20, "E": 4}
    sample = scorer_dict()
    for key in ("tiers", "caps", "bands", "conflict"):
        assert read_rules("scorer_v0_1.json")[key] == sample[key], key


def test_the_packaged_disclosures_say_what_the_spec_demands() -> None:
    notes = load_scorer("scorer_v0_1", FACTORS).rules.notes
    assert notes.base == (
        "权重与方向是预设的，没有经过回测；分数是各因子按预设方向的合计，不代表历史胜率。",
    )
    assert notes.shadow == "线上并行只能发现实现与口径问题，不构成统计显著性证明。"
    assert notes.proxy == "部分因子的历史口径与线上口径不同（如已结算费率 / 预测费率）。"
    everything = "".join((*notes.base, notes.shadow, notes.proxy, notes.unlicensed))
    for banned in ("预测分", "准确率", "胜率保证"):
        assert banned not in everything


def test_the_packaged_config_hash_is_pinned() -> None:
    """规则文件一经上线不再修改：这里失败说明有人改了内容，应当出新版本而不是改哈希。"""
    data = read_rules("scorer_v0_1.json")
    assert load_scorer("scorer_v0_1", FACTORS).config_hash == config_hash(data) == PINNED_HASH
    reformatted = json.loads(json.dumps(dict(reversed(data.items())), indent=7))
    assert config_hash(reformatted) == PINNED_HASH


PINNED_HASH = "05991043542c"
