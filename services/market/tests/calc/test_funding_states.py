"""费率状态（`v1.json` 的 `funding` 段）：互斥且完备、判定边界、加载规则文件时校验能拦错。"""

from __future__ import annotations

import json
from importlib import resources
from typing import Any

import pytest

from market.rules import DEFAULT_RULES_FILE, MarketRules, RulesError, parse_rules
from market.rules.funding_states import (
    classify_direction,
    classify_level,
    expand_states,
    funding_problems,
    resolve_state,
)


def _raw() -> dict[str, Any]:
    text = resources.files("market.rules").joinpath(DEFAULT_RULES_FILE).read_text(encoding="utf-8")
    data: dict[str, Any] = json.loads(text)
    return data


def test_funding_rules_live_in_one_file_only() -> None:
    """P5 规格 2.2：费率规则只留 `v1.json` 的 `funding` 段，没有第二份会被误改的表。"""
    files = [f for f in resources.files("market.rules").iterdir() if f.name.endswith(".json")]
    with_motions = [f.name for f in files if '"motions"' in f.read_text(encoding="utf-8")]
    assert with_motions == [DEFAULT_RULES_FILE]


def test_states_are_mutually_exclusive_and_complete(rules: MarketRules) -> None:
    levels = [level.code for level in rules.funding.levels]
    assert levels == ["extreme", "elevated", "neutral", "negative"]
    states = expand_states(rules.funding)
    keys = [(s.level, s.oi, s.px) for s in states]
    assert len(set(keys)) == len(keys) == 4 * 9
    assert len({s.code for s in states}) == 36
    assert len({s.label for s in states}) == 36
    assert {s.level for s in states} == set(levels)
    assert all(s.label and s.tone in {"bullish", "bearish", "neutral", "caution"} for s in states)


RATES = [-1.0, -0.02, -1e-9, 0.0, 0.01, 0.02, 0.035, 0.05, 0.4]
CHANGES = [-5.0, -0.3, -0.25, -0.2, -0.1, 0.0, 0.1, 0.2, 0.25, 0.3, 5.0]


@pytest.mark.parametrize("rate", RATES)
def test_any_numeric_input_resolves_to_one_table_state(rules: MarketRules, rate: float) -> None:
    levels, states = rules.funding.levels, expand_states(rules.funding)
    for oi_change in CHANGES:
        for px_change in CHANGES:
            state = resolve_state(rules.funding, rate, oi_change, px_change)
            assert states.count(state) == 1
            level = next(lv for lv in levels if lv.code == state.level)
            assert level.min_rate_8h_pct is None or rate >= level.min_rate_8h_pct
            higher = levels[: levels.index(level)]
            assert all(rate < lv.min_rate_8h_pct for lv in higher if lv.min_rate_8h_pct is not None)


@pytest.mark.parametrize(
    ("rate", "code"),
    [(0.05, "extreme"), (0.0499, "elevated"), (0.02, "elevated"), (0.0199, "neutral"),
     (0.0, "neutral"), (-0.0001, "negative")],
)  # fmt: skip
def test_classify_level_boundaries(rules: MarketRules, rate: float, code: str) -> None:
    assert classify_level(rate, rules.funding).code == code


@pytest.mark.parametrize(
    ("change", "flat", "expected"),
    [
        (0.3, 0.3, "up"), (0.2999, 0.3, "flat"), (-0.3, 0.3, "down"), (-0.2999, 0.3, "flat"),
        (0.0, 0.3, "flat"), (0.0, 0.0, "flat"), (1e-9, 0.0, "up"), (-1e-9, 0.0, "down"),
    ],
)  # fmt: skip
def test_classify_direction_boundaries(change: float, flat: float, expected: str) -> None:
    assert classify_direction(change, flat) == expected


def test_expand_states_composes_code_label_and_tone(rules: MarketRules) -> None:
    by_key = {(s.level, s.oi, s.px): s for s in expand_states(rules.funding)}
    crowded = by_key[("extreme", "up", "up")]
    assert (crowded.code, crowded.label, crowded.tone) == (
        "extreme_oi_up_px_up", "极高·增仓上行", "caution",
    )  # fmt: skip
    squeeze = by_key[("negative", "down", "up")]
    assert (squeeze.code, squeeze.tone) == ("negative_oi_down_px_up", "neutral")


def _mutated(mutate: Any) -> str:
    """改动 `v1.json` 的 `funding` 段，返回整份规则文件的 JSON。"""
    raw = _raw()
    mutate(raw["funding"])
    return json.dumps(raw)


def _swap_levels(raw: dict[str, Any]) -> None:
    raw["levels"][0], raw["levels"][1] = raw["levels"][1], raw["levels"][0]


def _drop_motion(raw: dict[str, Any]) -> None:
    raw["motions"].pop()


def _duplicate_motion(raw: dict[str, Any]) -> None:
    raw["motions"][-1] = dict(raw["motions"][0])


def _bounded_last_level(raw: dict[str, Any]) -> None:
    raw["levels"][-1]["min_rate_8h_pct"] = -1.0


def _null_middle_level(raw: dict[str, Any]) -> None:
    raw["levels"][1]["min_rate_8h_pct"] = None


def _duplicate_level_code(raw: dict[str, Any]) -> None:
    raw["levels"][1]["code"] = raw["levels"][0]["code"]


def _duplicate_motion_code(raw: dict[str, Any]) -> None:
    raw["motions"][1]["code"] = raw["motions"][0]["code"]


def _colliding_state_codes(raw: dict[str, Any]) -> None:
    raw["levels"][0]["code"], raw["levels"][1]["code"] = "a_b", "a"
    raw["motions"][0]["code"], raw["motions"][1]["code"] = "c", "b_c"


def _no_levels(raw: dict[str, Any]) -> None:
    raw["levels"] = []


def _unknown_key(raw: dict[str, Any]) -> None:
    raw["surprise"] = 1


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (_swap_levels, "严格降序"),
        (_drop_motion, "9 种组合"),
        (_duplicate_motion, "9 种组合"),
        (_bounded_last_level, "最后一档"),
        (_null_middle_level, "最后一档"),
        (_duplicate_level_code, "levels 的 code 重复"),
        (_duplicate_motion_code, "motions 的 code 重复"),
        (_colliding_state_codes, "state_code 重复"),
        (_no_levels, "最后一档"),
        (_unknown_key, r"funding\.surprise"),
    ],
)
def test_loading_the_rules_rejects_inconsistent_funding_states(mutate: Any, match: str) -> None:
    """互斥、完备与代码唯一的校验在加载 `v1.json` 时执行，写错的规则文件启动即报错。"""
    with pytest.raises(RulesError, match=match):
        parse_rules(_mutated(mutate))


def test_colliding_composed_codes_are_reported(rules: MarketRules) -> None:
    levels = (
        rules.funding.levels[0].model_copy(update={"code": "a_b"}),
        rules.funding.levels[1].model_copy(update={"code": "a"}),
        *rules.funding.levels[2:],
    )
    motions = (
        rules.funding.motions[0].model_copy(update={"code": "c"}),
        rules.funding.motions[1].model_copy(update={"code": "b_c"}),
        *rules.funding.motions[2:],
    )
    broken = rules.funding.model_copy(update={"levels": levels, "motions": motions})
    assert any("state_code" in p for p in funding_problems(broken))
    assert funding_problems(rules.funding) == []


def test_resolve_state_fails_loudly_on_unvalidated_rules(rules: MarketRules) -> None:
    no_floor = rules.funding.model_copy(update={"levels": rules.funding.levels[:-1]})
    with pytest.raises(ValueError, match="水位"):
        classify_level(-1.0, no_floor)
    no_motion = rules.funding.model_copy(update={"motions": rules.funding.motions[:-1]})
    with pytest.raises(ValueError, match="方向组合"):
        resolve_state(no_motion, 0.01, 0.0, 0.0)
