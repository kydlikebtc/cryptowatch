"""规则文件的读取、规范化与三份包内规则。"""

from __future__ import annotations

from pathlib import Path

import pytest

from quant.outcomes import load_outcome_rules, parse_outcome_rules, sample_tag
from quant.pivots.conditions import CONDITION_IDS
from quant.pivots.models import load_pivot_rules, parse_pivot_rules
from quant.rules import RulesError, canonical_json, config_hash, parse_json, read_rules


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        ("{", "不是合法 JSON"),
        ("[]", "顶层必须是对象"),
        ('{"a": NaN}', "不允许 NaN"),
        ('{"a": 1, "a": 2}', "键重复"),
    ],
)
def test_malformed_json_is_rejected(raw: str, match: str) -> None:
    with pytest.raises(RulesError, match=match):
        parse_json(raw, name="x.json")


def test_missing_file_is_a_rules_error(tmp_path: Path) -> None:
    with pytest.raises(RulesError, match="读不到规则文件"):
        read_rules("factors_v1.json", tmp_path / "没有.json")


def test_config_hash_is_stable_and_order_free() -> None:
    assert canonical_json({"b": 1, "a": "甲"}) == '{"a":"甲","b":1}'
    assert config_hash({"b": 1, "a": 2}) == config_hash({"a": 2, "b": 1})
    # 固定向量：算法一变，所有已落库的版本标识就对不上了。
    assert config_hash({"a": 1}) == "015abd7f5cc5"


def test_outcome_rules_match_the_spec() -> None:
    rules = load_outcome_rules()
    assert rules.windows_h == (1, 4, 24, 72)
    assert (rules.settle_delay_min, rules.min_coverage_pct, rules.give_up_h) == (15, 90, 48)
    assert rules.exclude_cats == ("system",)
    assert [sample_tag(n, rules) for n in (0, 29, 30, 99, 100)] == [
        "insufficient", "insufficient", "low_confidence", "low_confidence", "ok",
    ]  # fmt: skip


def test_outcome_rules_semantics() -> None:
    data = read_rules("outcomes_v1.json")
    with pytest.raises(RulesError, match="升序"):
        parse_outcome_rules({**data, "windows_h": [4, 1]})
    with pytest.raises(RulesError, match="小于 ok_n"):
        parse_outcome_rules({**data, "min_n": 100})


def test_pivot_rules_match_the_spec() -> None:
    rules = load_pivot_rules()
    assert tuple(c.id for c in rules.conditions) == CONDITION_IDS
    assert {m.id: m.points for m in rules.models} == {
        "M1": {"X2": 60, "X3": 40, "X4": 40},
        "M2": {"X5": 50, "X6": 50},
        "M3": {"X7": 60, "X12": 40, "X2": 40},
        "M4": {"X8": 34, "X9": 33, "X11": 33},
    }
    assert all(m.threshold == 100 for m in rules.models)
    assert len(rules.combos.conditions) == 9
    assert rules.combos.delayed_conditions == {"X10": 180, "X12": 180}


def test_pivot_rules_semantics() -> None:
    data = read_rules("pivot_models_v1.json")
    with pytest.raises(RulesError, match="conditions 必须依次"):
        parse_pivot_rules({**data, "conditions": data["conditions"][:-1]})
    with pytest.raises(RulesError, match="models 必须依次"):
        parse_pivot_rules({**data, "models": data["models"][::-1]})
    gated = [{**data["models"][0], "points": {"X1": 100}}, *data["models"][1:]]
    with pytest.raises(RulesError, match="门槛 X1"):
        parse_pivot_rules({**data, "models": gated})
    weak = [{**data["models"][0], "points": {"X2": 60}}, *data["models"][1:]]
    with pytest.raises(RulesError, match="达不到阈值"):
        parse_pivot_rules({**data, "models": weak})
    combos = {**data["combos"], "conditions": ["X2", "X10"]}
    with pytest.raises(RulesError, match="不许重复"):
        parse_pivot_rules({**data, "combos": combos})
