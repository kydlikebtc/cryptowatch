"""评分规则的模型、语义校验与配置哈希。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from quant.factors.spec import FactorSet, load_factor_set
from quant.rules import RulesError
from quant.scorer.model import load_scorer, parse_scorer

from .scorer_sample import provenance_dict, scorer_dict


@pytest.fixture(scope="module")
def factors() -> FactorSet:
    return load_factor_set()


def _with_weight(target: str, /, **changes: Any) -> dict[str, Any]:
    data = scorer_dict()
    weights = [{**w, **changes} if w["factor"] == target else w for w in data["weights"]]
    return {**data, "weights": weights}


def test_prior_weights_from_the_spec_pass_every_check(factors: FactorSet) -> None:
    loaded = parse_scorer(scorer_dict(), factors, name="样例")
    rules = loaded.rules
    core = sum(w.weight for w in rules.weights if w.layer == "core")
    assert (core, sum(w.weight for w in rules.weights)) == (80, 100)
    assert len(rules.weights) == 19
    assert rules.weight_of()["P_funding_8h"].sign == -1
    assert len(loaded.config_hash) == 12


def test_config_hash_ignores_key_order_but_not_values(factors: FactorSet) -> None:
    base = parse_scorer(scorer_dict(), factors, name="a").config_hash
    shuffled = dict(reversed(list(scorer_dict().items())))
    assert parse_scorer(shuffled, factors, name="b").config_hash == base
    assert parse_scorer(scorer_dict(min_coverage=0.5), factors, name="c").config_hash != base


@pytest.mark.parametrize(
    ("data", "match"),
    [
        (_with_weight("F_zspot_24h", weight=9), "合计必须是 100"),
        (_with_weight("F_zspot_24h", weight=21), "超过上限"),
        (_with_weight("E_btc_qqq", weight=6), "超过上限 5"),
        (_with_weight("E_btc_qqq", layer="core"), "核心层只放 A 级"),
        (_with_weight("S_ma55_dist", layer="satellite"), "卫星层合计"),
        (_with_weight("F_zperp_7d", factor="F_zperp_24h"), "因子重复"),
        (_with_weight("F_zperp_7d", factor="F_nope"), "不在因子集里"),
        (_with_weight("P_funding_8h", sign=1), "先验方向 -1"),
        (_with_weight("S_va_pos", cat_map={"above": 1.0}), "恰好覆盖"),
        (_with_weight("S_va_pos", sign=-1), "sign 必须为 1"),
        (_with_weight("F_zspot_24h", cat_map={"x": 1.0}), "cat_map"),
        (scorer_dict(factor_set_version="factors-v9"), "factor_set_version"),
        (scorer_dict(status="calibrated"), "calibrated"),
        (scorer_dict(tiers=[{"abs_norm_gte": 0.3, "mult": 1}, {"abs_norm_gte": 0.6, "mult": 1}]),
         "严格降序"),
        (scorer_dict(bands=scorer_dict()["bands"][:4]), "bands 必须依次"),
        (scorer_dict(conflict={"factor": "S_mom_24h", "pctile_hi": 90, "pctile_lo": 10}), "按分位"),
        (scorer_dict(conflict={"factor": "X", "pctile_hi": 90, "pctile_lo": 10}),
         "conflict.factor"),
        (scorer_dict(extra=1), "不符合模型"),
        (scorer_dict(scorer_version="v1"), "不符合模型"),
    ],
)  # fmt: skip
def test_inconsistent_rules_are_rejected(
    data: dict[str, Any], match: str, factors: FactorSet
) -> None:
    with pytest.raises(RulesError, match=match):
        parse_scorer(data, factors, name="坏规则")


def test_family_cap_is_enforced(factors: FactorSet) -> None:
    caps = {**scorer_dict()["caps"], "family": 30}
    with pytest.raises(RulesError, match=r"单族权重超过上限 30.*'F': 40"):
        parse_scorer(scorer_dict(caps=caps), factors, name="坏规则")


def test_bands_must_be_contiguous(factors: FactorSet) -> None:
    bands = [{**b} for b in scorer_dict()["bands"]]
    bands[2]["min_score"] = -10
    with pytest.raises(RulesError, match="首尾相接"):
        parse_scorer(scorer_dict(bands=bands), factors, name="坏规则")


def test_fitted_rules_may_flip_a_prior_sign_only_with_provenance(factors: FactorSet) -> None:
    flipped = {**_with_weight("P_funding_8h", sign=1), "provenance": provenance_dict()}
    loaded = parse_scorer({**flipped, "status": "calibrated"}, factors, name="定权版")
    assert loaded.rules.provenance is not None
    unchecked = {**flipped, "status": "calibrated", "provenance": provenance_dict(checked=False)}
    with pytest.raises(RulesError, match="留出集"):
        parse_scorer(unchecked, factors, name="坏规则")


def test_holdout_numbers_come_together(factors: FactorSet) -> None:
    broken = {**provenance_dict(), "holdout": {"checked": True, "ic": 0.1}}
    with pytest.raises(RulesError, match="同时有值"):
        parse_scorer(scorer_dict(provenance=broken), factors, name="坏规则")


def test_load_checks_that_file_name_and_version_agree(factors: FactorSet, tmp_path: Path) -> None:
    text = json.dumps(scorer_dict(), ensure_ascii=False)
    (tmp_path / "scorer_v0_1.json").write_text(text, encoding="utf-8")
    loaded = load_scorer("scorer_v0_1", factors, rules_dir=tmp_path)
    assert loaded.rules.scorer_version == "scorer_v0_1"
    (tmp_path / "scorer_v0_2.json").write_text(text, encoding="utf-8")
    with pytest.raises(RulesError, match="应为 scorer_v0_2"):
        load_scorer("scorer_v0_2", factors, rules_dir=tmp_path)
    with pytest.raises(RulesError, match="读不到规则文件"):
        load_scorer("scorer_v9", factors, rules_dir=tmp_path)
