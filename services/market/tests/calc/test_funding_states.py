"""费率状态规则表 `funding_states_v1.json`：可加载、互斥且完备、与 v1.json 一致、校验能拦错。"""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from market.rules import MarketRules, RulesError
from market.rules.funding_states import (
    DEFAULT_FUNDING_STATES_FILE,
    classify_direction,
    classify_level,
    expand_states,
    funding_problems,
    load_funding_states,
    parse_funding_states,
    resolve_state,
)


def _raw() -> dict[str, Any]:
    text = (
        resources.files("market.rules")
        .joinpath(DEFAULT_FUNDING_STATES_FILE)
        .read_text(encoding="utf-8")
    )
    data: dict[str, Any] = json.loads(text)
    return data


def test_default_table_loads_with_version() -> None:
    table = load_funding_states()
    assert table.rule_version == "funding-states-v1"
    assert [level.code for level in table.rules.levels] == [
        "extreme", "elevated", "neutral", "negative",
    ]  # fmt: skip
    assert len(table.states) == 4 * 9


def test_default_table_agrees_with_market_rules(rules: MarketRules) -> None:
    # 费率规则有两处落盘（规格点名的 funding_states_v1.json 与汇总的 v1.json），必须逐字段一致。
    assert load_funding_states().rules == rules.funding


def test_states_are_mutually_exclusive_and_complete() -> None:
    table = load_funding_states()
    keys = [(s.level, s.oi, s.px) for s in table.states]
    assert len(set(keys)) == len(keys) == 36
    assert len({s.code for s in table.states}) == 36
    assert len({s.label for s in table.states}) == 36
    assert {s.level for s in table.states} == {"extreme", "elevated", "neutral", "negative"}
    assert all(
        s.label and s.tone in {"bullish", "bearish", "neutral", "caution"} for s in table.states
    )


RATES = [-1.0, -0.02, -1e-9, 0.0, 0.01, 0.02, 0.035, 0.05, 0.4]
CHANGES = [-5.0, -0.3, -0.25, -0.2, -0.1, 0.0, 0.1, 0.2, 0.25, 0.3, 5.0]


@pytest.mark.parametrize("rate", RATES)
def test_any_numeric_input_resolves_to_one_table_state(rate: float) -> None:
    table = load_funding_states()
    for oi_change in CHANGES:
        for px_change in CHANGES:
            state = resolve_state(table.rules, rate, oi_change, px_change)
            assert table.states.count(state) == 1
            level = next(lv for lv in table.rules.levels if lv.code == state.level)
            assert level.min_rate_8h_pct is None or rate >= level.min_rate_8h_pct
            higher = table.rules.levels[: table.rules.levels.index(level)]
            assert all(rate < lv.min_rate_8h_pct for lv in higher if lv.min_rate_8h_pct is not None)


@pytest.mark.parametrize(
    ("rate", "code"),
    [(0.05, "extreme"), (0.0499, "elevated"), (0.02, "elevated"), (0.0199, "neutral"),
     (0.0, "neutral"), (-0.0001, "negative")],
)  # fmt: skip
def test_classify_level_boundaries(rate: float, code: str) -> None:
    assert classify_level(rate, load_funding_states().rules).code == code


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


def test_load_from_path_and_missing_file(tmp_path: Path) -> None:
    path = tmp_path / "states.json"
    path.write_text(json.dumps({**_raw(), "rule_version": "funding-states-v9"}), encoding="utf-8")
    assert load_funding_states(path).rule_version == "funding-states-v9"
    with pytest.raises(RulesError, match="读不到"):
        load_funding_states(tmp_path / "missing.json")


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        ("{not json", "不是合法 JSON"),
        ("[1, 2]", "JSON 对象"),
        (json.dumps({"levels": []}), "rule_version"),
        (json.dumps({"rule_version": "", "levels": []}), "rule_version"),
        (json.dumps({"rule_version": "x", "levels": []}), "不符合模型"),
    ],
)
def test_parse_rejects_malformed_documents(raw: str, match: str) -> None:
    with pytest.raises(RulesError, match=match):
        parse_funding_states(raw)


def _mutated(mutate: Any) -> str:
    raw = _raw()
    mutate(raw)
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
        (_no_levels, "最后一档"),
        (_unknown_key, "surprise"),
    ],
)
def test_parse_rejects_inconsistent_tables(mutate: Any, match: str) -> None:
    with pytest.raises(RulesError, match=match):
        parse_funding_states(_mutated(mutate))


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
