"""证据文件：结论与数字不许矛盾；包内那份与因子集、评分规则对得上。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from quant.evidence import EVIDENCE_VERSION, load_evidence, parse_evidence
from quant.factors.spec import load_factor_set_version
from quant.rules import RulesError
from quant.scorer.model import load_scorer

WINDOW: dict[str, Any] = {
    "window_h": 24, "ic": 0.04, "t_adj": 3.2, "n_eff": 1_900, "same_sign_folds": 15, "folds": 18,
    "passed_fdr": True,
}  # fmt: skip
WEAK = {**WINDOW, "window_h": 72, "passed_fdr": False}


def _file(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "evidence_version": EVIDENCE_VERSION, "run_id": "r1", "data_hash": "h", "from_ms": 0,
        "to_ms": 10, "dev_end_ms": 10,
        "factors": {"F_x": {"verdict": "supports", "windows": [WINDOW, WEAK]}},
        "scorers": {
            "scorer_v0_1": {"verdict": "not_significant", "in_sample": False, "windows": [WEAK]}
        },
    }  # fmt: skip
    return {**base, **changes}


def _factor(verdict: str, *windows: dict[str, Any]) -> dict[str, Any]:
    return _file(factors={"F_x": {"verdict": verdict, "windows": list(windows)}})


def test_a_consistent_file_loads_from_disk(tmp_path: Path) -> None:
    path = tmp_path / "evidence_v1.json"
    path.write_text(json.dumps(_file()), encoding="utf-8")
    evidence = load_evidence(path)
    assert evidence.factors["F_x"].windows[0].same_sign_folds == 15
    assert not evidence.scorers["scorer_v0_1"].in_sample
    assert parse_evidence(_factor("insufficient")).factors["F_x"].windows == ()


@pytest.mark.parametrize(
    ("data", "match"),
    [
        (_file(to_ms=11), "只能来自开发区"),
        (_file(from_ms=11), "只能来自开发区"),
        (_file(evidence_version="evidence-v2"), "evidence_version"),
        (_file(extra=1), "extra"),
        (_factor("supports", WEAK), "多重检验"),
        (_factor("not_significant", WINDOW), "多重检验"),
        (_factor("not_significant"), "insufficient"),
        (_factor("insufficient", WEAK), "insufficient"),
        (_factor("supports", WEAK, WINDOW), "升序"),
        (_factor("supports", WINDOW, WINDOW), "升序"),
        (_factor("supports", {**WINDOW, "same_sign_folds": 19}), "same_sign_folds"),
        (_factor("supports", {**WINDOW, "ic": 1.01}), "ic"),
        (_factor("supports", {**WINDOW, "t_adj": float("nan")}), "t_adj"),
        (_factor("maybe", WINDOW), "verdict"),
    ],
)  # fmt: skip
def test_contradictions_are_rejected(data: dict[str, Any], match: str) -> None:
    with pytest.raises(RulesError, match=match):
        parse_evidence(data)


def test_missing_file_is_an_error_the_caller_can_handle(tmp_path: Path) -> None:
    with pytest.raises(RulesError, match="读不到"):
        load_evidence(tmp_path / "nope.json")


# ---------------------------------------------------------------- 随包发布的那一份
SHIPPED = load_evidence()
V2 = load_factor_set_version("factors-v2")
BOUND = {"scorer_v0_1": "factors-v1", "scorer_v0_2": "factors-v2", "scorer_v1_0": "factors-v2"}


def _direction(factor_id: str) -> int:
    weights = load_scorer("scorer_v0_2", V2).rules.weight_of()
    return weights[factor_id].sign if factor_id in weights else V2.by_id()[factor_id].prior_sign


def test_shipped_factors_belong_to_the_set_and_only_unmapped_categories_are_absent() -> None:
    specs = V2.by_id()
    assert SHIPPED.factors.keys() <= specs.keys()
    missing = specs.keys() - SHIPPED.factors.keys()
    enabled = {name for name in missing if specs[name].enabled}
    unmapped = {"S_breakout_state", "S_wave_phase", "E_event_window"}
    assert enabled == unmapped, "没有分值映射，算不出 IC"


def test_shipped_verdicts_follow_the_registered_rule() -> None:
    for factor_id, item in SHIPPED.factors.items():
        assert {window.folds for window in item.windows} <= set(range(1, 19))
        sign = _direction(factor_id)
        passed = [window.ic * sign for window in item.windows if window.passed_fdr]
        expected = (
            "insufficient" if not item.windows
            else "opposite" if any(aligned < 0 for aligned in passed)
            else "supports" if passed
            else "not_significant"
        )  # fmt: skip
        assert item.verdict == expected, factor_id


def test_shipped_scorers_exist_and_only_the_fitted_one_is_in_sample() -> None:
    assert SHIPPED.scorers.keys() == BOUND.keys()
    for name, factors in BOUND.items():
        rules = load_scorer(name, load_factor_set_version(factors)).rules
        in_sample = rules.provenance is not None and rules.provenance.train_to_ms is not None
        assert SHIPPED.scorers[name].in_sample == in_sample
    assert SHIPPED.scorers["scorer_v0_1"] == SHIPPED.scorers["scorer_v0_2"], "权重相同"


def test_shipped_file_and_the_fitted_scorer_come_from_the_same_dev_region() -> None:
    made = load_scorer("scorer_v1_0", V2).rules.provenance
    assert made is not None
    assert (made.train_from_ms, made.train_to_ms) == (SHIPPED.from_ms, SHIPPED.to_ms)
    assert made.data_hash == SHIPPED.data_hash
    assert SHIPPED.to_ms < SHIPPED.dev_end_ms == 1_753_963_200_000
    assert made.holdout is not None
    assert not made.holdout.checked


def test_the_fitted_scorer_keeps_every_gate() -> None:
    """核心层只放 A 级因子、恰好 80 分、单项不超过 20；状态仍是试验，只供影子并行。"""
    rules = load_scorer("scorer_v1_0", V2).rules
    core = {w.factor: w.weight for w in rules.weights if w.layer == "core" and w.weight}
    satellite = {w.factor: w.weight for w in rules.weights if w.layer == "satellite"}
    base = load_scorer("scorer_v0_2", V2).rules
    assert rules.status == "experimental"
    assert core == {"F_cvd_px_gap": 20, "P_basis_z30": 20, "V_atr_pct_4h": 20, "S_div_active": 20}
    assert {V2.by_id()[name].history_class for name in core} == {"A"}
    assert satellite == {w.factor: w.weight for w in base.weights if w.layer == "satellite"}
    for name in core:
        (day,) = [w for w in SHIPPED.factors[name].windows if w.window_h == 24]
        assert abs(day.t_adj) >= 2
        assert day.n_eff >= 250
        assert day.same_sign_folds >= 0.7 * day.folds
