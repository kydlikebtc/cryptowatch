"""规则文件：内置 v0.3 的数值与规格 4.2 一致；旧文件仍可加载；写错的规则启动即报错。"""

import json
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from contract import SqueezeRules
from squeeze.rules import RulesError, load_rules, parse_rules


def _tiers(tiers: Any) -> list[tuple[float, int]]:
    return [(t.threshold, t.score) for t in tiers]


def test_builtin_rules_match_spec(rules: SqueezeRules) -> None:
    f = rules.factors
    assert rules.rule_version == "v0.3"
    assert rules.score_cap == 100
    assert f.f1.no_spot_score == 20
    assert [(s.interval_h, s.score) for s in f.f1.interval_scores] == [(1, 14), (4, 12)]
    assert f.f2.max_oi_m == 36.0
    assert _tiers(f.f2.ratio_lt) == [(0.2, 10), (0.4, 6)]
    assert _tiers(f.f3.doi_gte) == [(80.0, 26), (40.0, 20), (20.0, 14), (10.0, 6)]
    assert _tiers(f.f4.funding_lte) == [(-0.05, 14), (-0.01, 8), (-0.005, 6)]
    assert (f.f4.basis_lte_pct, f.f4.basis_bonus) == (-0.35, 4)
    assert _tiers(f.f5.ls_div_gte) == [(1.5, 8), (1.3, 6)]
    assert (f.f5.glb_ls_lt, f.f5.glb_ls_bonus) == (0.95, 4)
    assert _tiers(f.f6.max_3d_gte) == [(80.0, 10), (45.0, 6)]
    assert (f.f6.dd_7d_min_pct, f.f6.dd_7d_max_pct, f.f6.dd_bonus) == (-45.0, -10.0, 6)


def test_builtin_baselines(rules: SqueezeRules) -> None:
    t, p, d, s = rules.stage_thresholds, rules.prefilter, rules.dual, rules.signals
    assert (t.pumping_chg_24h_gte, t.ignite_score_gte, t.stealth_score_gte) == (40.0, 52, 56)
    assert (t.washout_max_3d_30d_gte, t.washout_dd_7d_lte) == (60.0, -15.0)
    assert (p.min_vol_24h_usd, p.abs_chg_24h_gte_pct, p.funding_lte_pct) == (5e6, 8.0, -0.005)
    assert (p.top_vol_rank, p.deep_scan_limit, p.include_no_spot) == (150, 150, True)
    assert set(d.strong_stages) == {"STEALTH", "IGNITE", "PUMPING"}
    assert (d.neg_funding_lte_pct, d.funding_diff_gte_pct) == (-0.01, 0.02)
    assert d.max_price_diff_pct == 5.0
    assert (s.cooldown_h, s.windows_h, s.settle_delay_min) == (6.0, (4, 24, 48, 72), 15)
    assert (s.min_kline_coverage_pct, s.stats_days, s.max_rows) == (90.0, 7, 200)
    assert (s.repeat_in_stage, s.stage_gap_min, s.perf_periods_d) == (False, 30, (7, 90))


def _builtin(name: str) -> dict[str, Any]:
    raw = resources.files("squeeze.rules").joinpath(name).read_text("utf-8")
    data: dict[str, Any] = json.loads(raw)
    return data


def test_v0_2_only_changes_when_signals_are_recorded() -> None:
    """评分、阶段与文案一字未动：两版的分数可以直接比，变的只有信号口径。"""
    old, new = _builtin("v0_1.json"), _builtin("v0_2.json")
    assert (old.pop("rule_version"), new.pop("rule_version")) == ("v0.1", "v0.2")
    added = {k: v for k, v in new["signals"].items() if k not in old["signals"]}
    assert added == {"repeat_in_stage": False, "stage_gap_min": 30, "perf_periods_d": [7, 90]}
    kept = {k: v for k, v in new["signals"].items() if k in old["signals"]}
    assert {**new, "signals": kept} == old


def test_v0_3_only_adds_the_price_check() -> None:
    old, new = _builtin("v0_2.json"), _builtin("v0_3.json")
    assert (old.pop("rule_version"), new.pop("rule_version")) == ("v0.2", "v0.3")
    assert new["dual"].pop("max_price_diff_pct") == 5.0
    assert new == old


def test_rules_without_the_price_check_are_pointed_out(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "v0_2.json"
    path.write_text(json.dumps(_builtin("v0_2.json")), encoding="utf-8")
    assert load_rules(path).dual.max_price_diff_pct is None
    assert "dual_price_check_off" in {r.getMessage() for r in caplog.records}
    caplog.clear()
    load_rules()
    assert "dual_price_check_off" not in {r.getMessage() for r in caplog.records}


def test_previous_rule_file_still_loads_with_its_old_behaviour(tmp_path: Path) -> None:
    path = tmp_path / "v0_1.json"
    path.write_text(json.dumps(_builtin("v0_1.json")), encoding="utf-8")
    s = load_rules(path).signals
    assert (s.repeat_in_stage, s.stage_gap_min, s.perf_periods_d) == (True, 0, ())


def _mutated(rules: SqueezeRules, path: tuple[str | int, ...], value: Any) -> str:
    data = json.loads(rules.model_dump_json())
    node = data
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return json.dumps(data)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("factors", "f3", "doi_gte", 0, "threshold"), 5.0),
        (("factors", "f2", "ratio_lt", 0, "threshold"), 0.9),
        (("factors", "f4", "funding_lte", 0, "threshold"), 0.0),
        (("factors", "f1", "interval_scores", 1, "interval_h"), 1),
        (("factors", "f6", "dd_7d_min_pct"), -5.0),
        (("stage_thresholds", "ignite_chg_24h_lt"), 12.0),
        (("stage_thresholds", "stealth_chg_24h_gte"), 12.0),
        (("stages", 0, "code"), "WATCH"),
        (("dual", "tags", 0, "prio"), 1),
        (("signals", "windows_h"), [4, 12]),
        (("signals", "windows_h"), [4, 4]),
    ],
)
def test_semantic_errors_rejected(
    rules: SqueezeRules, path: tuple[str | int, ...], value: Any
) -> None:
    with pytest.raises(RulesError, match="语义错误"):
        parse_rules(_mutated(rules, path, value), source="test")


def test_model_errors_rejected(rules: SqueezeRules) -> None:
    with pytest.raises(RulesError, match="不符合"):
        parse_rules(_mutated(rules, ("score_cap",), 500), source="test")
    with pytest.raises(RulesError, match="不符合"):
        parse_rules("{not json", source="test")


def test_load_from_path(tmp_path: Path, rules: SqueezeRules) -> None:
    custom = tmp_path / "rules.json"
    custom.write_text(_mutated(rules, ("rule_version",), "v9.9"), encoding="utf-8")
    assert load_rules(custom).rule_version == "v9.9"
    with pytest.raises(RulesError, match="读不到"):
        load_rules(tmp_path / "missing.json")
