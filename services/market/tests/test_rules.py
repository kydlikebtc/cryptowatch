"""规则表：默认文件可加载、与规格的阈值一致、语义校验能拦住写错的配置。"""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from contract.samples import build_options_block
from market.rules import DEFAULT_RULES_FILE, RulesError, load_rules, parse_rules


def _raw() -> dict[str, Any]:
    text = resources.files("market.rules").joinpath(DEFAULT_RULES_FILE).read_text(encoding="utf-8")
    data: dict[str, Any] = json.loads(text)
    return data


def test_default_rules_match_the_spec() -> None:
    rules = load_rules()
    assert rules.rule_version == "market-rules-v2"
    assert (rules.kpi.atr_period, rules.kpi.ma_period, rules.kpi.maxpain_window_h) == (14, 55, 168)
    assert (rules.basis.regular.abs_val_pct, rules.basis.regular.abs_z) == (0.08, 2.2)
    assert (rules.basis.super_.abs_val_pct, rules.basis.super_.abs_z) == (0.15, 3.5)
    assert (rules.spot.zone_bucket_usd, rules.spot.wall_bucket_usd, rules.spot.wall_depth_pct) == (
        500, 50, 3,
    )  # fmt: skip
    assert (rules.spot.zone_top_n, rules.spot.wall_top_n) == (3, 3)
    assert (rules.vp.day.bin_usd, rules.vp.week.bin_usd, rules.vp.month.bin_usd) == (10, 25, 50)
    assert (
        rules.vp.day.naked_lookback, rules.vp.week.naked_lookback, rules.vp.month.naked_lookback,
    ) == (30, 12, 6)  # fmt: skip
    assert rules.vp.value_area_pct == 70
    assert rules.vp.venues == ("binance", "bybit", "okx")
    assert rules.options.gex_move_pct == 1
    assert rules.options.skew_target_days == 7
    assert rules.options.skew_delta == 0.25
    assert list(rules.ladder.categories) == ["structure", "naked_poc", "options", "orderbook"]
    assert rules.ladder.period_base["month"] > rules.ladder.period_base["week"]
    assert rules.ladder.period_base["week"] > rules.ladder.period_base["day"]
    assert len(rules.funding.motions) == 9
    assert (rules.oi.min_hours, rules.oi.min_hour_minutes) == (20, 55)


def test_default_rules_agree_with_contract_samples() -> None:
    """样例的版本号是写样例时的版本，不随规则文件升版；期权口径没变，文案必须一致。"""
    sample = build_options_block()
    assert sample.rule_version.startswith("market-rules-")
    assert sample.dealer_assumption == load_rules().options.dealer_assumption


@pytest.mark.parametrize("minutes", [0, 61, None])
def test_oi_min_hour_minutes_is_required_and_bounded(minutes: int | None) -> None:
    raw = _raw()
    del raw["oi"]["min_hour_minutes"]
    if minutes is not None:
        raw["oi"]["min_hour_minutes"] = minutes
    with pytest.raises(RulesError, match=r"oi\.min_hour_minutes"):
        parse_rules(json.dumps(raw))


def test_rules_are_immutable_and_reject_unknown_keys() -> None:
    rules = load_rules()
    with pytest.raises(Exception, match="frozen"):
        rules.rule_version = "x"  # type: ignore[misc]
    with pytest.raises(RulesError, match="surprise"):
        parse_rules(json.dumps({**_raw(), "surprise": 1}))


def test_load_from_path_and_missing_file(tmp_path: Path) -> None:
    path = tmp_path / "rules.json"
    path.write_text(json.dumps({**_raw(), "rule_version": "custom-v2"}), encoding="utf-8")
    assert load_rules(path).rule_version == "custom-v2"
    with pytest.raises(RulesError, match="读不到"):
        load_rules(tmp_path / "missing.json")
    with pytest.raises(RulesError, match="不符合模型"):
        parse_rules("{not json")


def _with(path: tuple[str, ...], value: object) -> str:
    raw = _raw()
    node: Any = raw
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return json.dumps(raw)


def test_semantic_problems_are_reported() -> None:
    raw = _raw()
    levels = raw["funding"]["levels"]
    cases = {
        "降序": _with(("funding", "levels"), [levels[1], levels[0], *levels[2:]]),
        "null": _with(("funding", "levels"), levels[:-1]),
        "9 种组合": _with(("funding", "motions"), raw["funding"]["motions"][:-1]),
        "ladder.categories": _with(("ladder", "categories"), {"structure": "成交量分布"}),
        "verdict_labels": _with(("oi", "verdict_labels"), {"open_long": "开多为主"}),
        "base_short_days": _with(("spot", "base_short_days"), 30),
        "basis.regular": _with(("basis", "regular"), {"abs_val_pct": 0.5, "abs_z": 2.2}),
        "macro.unavailable": _with(("macro", "unavailable"), [raw["macro"]["unavailable"][0]] * 2),
    }
    for expected, text in cases.items():
        with pytest.raises(RulesError, match=expected):
            parse_rules(text)
