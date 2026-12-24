"""研究与定权规则第 2 版：门槛与第 1 版逐项相同，只多登记，不放宽。"""

from __future__ import annotations

from importlib import resources
from typing import Any

import pytest

from quant.factors.spec import load_factor_set_version
from quant.rules import parse_json
from quant.scorer.model import load_scorer
from quant.series import HOUR_MS
from research.study._fit_rules import DEFAULT_FIT_FILE, fit_rules
from research.study._fragility import spare_hypotheses
from research.study._rules import DEFAULT_STUDY_FILE, EvidenceRules, study_rules
from research.study.splits import EMBARGO_H, split_holdout


def _raw(name: str) -> dict[str, Any]:
    return parse_json(
        resources.files("research.study").joinpath("rules", name).read_bytes(), name=name
    )


@pytest.mark.parametrize(
    ("old_name", "new_name"),
    [("study_v1.json", DEFAULT_STUDY_FILE), ("fit_v1.json", DEFAULT_FIT_FILE)],
)
def test_second_version_keeps_every_threshold(old_name: str, new_name: str) -> None:
    old, new = _raw(old_name), _raw(new_name)
    assert {key for key in old if old[key] != new[key]} == {"rule_version"}
    assert new["rule_version"].endswith("-v2")


def test_the_registered_dev_end_is_the_boundary_of_the_original_panel() -> None:
    """2020-01-01 至 2026-12-23 的面板按八成切分得到的留出集第一格；日后面板再长也不跟着动。"""
    split = split_holdout(1_577_836_800_000, 1_797_984_000_000)
    assert study_rules().dev_end_ms == split.holdout_from_ms == 1_753_963_200_000
    assert split.dev_to_ms == split.holdout_from_ms - EMBARGO_H * HOUR_MS


def test_the_new_factor_set_starts_from_an_equal_weight_copy() -> None:
    rules = fit_rules()
    assert rules.base_for("factors-v1") == "scorer_v0_1"
    assert rules.base_for("factors-v2") == "scorer_v0_2"
    old = load_scorer("scorer_v0_1", load_factor_set_version("factors-v1")).rules
    new = load_scorer("scorer_v0_2", load_factor_set_version("factors-v2")).rules
    assert (new.weights, new.caps, new.bands, new.target_h) == (
        old.weights, old.caps, old.bands, old.target_h,
    )  # fmt: skip


def test_category_labels_merge_only_where_registered() -> None:
    rules = study_rules().category
    assert rules.label("S_breakout_state", "up.hot.golden.active") == "up.active"
    assert rules.label("S_breakout_state", "none") == "none"
    assert rules.label("S_wave_phase", "a.b.c.d") == "a.b.c.d"


def test_evidence_windows_must_ascend() -> None:
    text = {"families": "x", "folds": "x", "verdict": "x", "scorers": ("s",)}
    with pytest.raises(ValueError, match="升序"):
        EvidenceRules.model_validate({**text, "windows_h": (24, 4)})


@pytest.mark.parametrize(
    ("q", "spare"), [(0.095, 5), (0.1, 0), (0.1001, 0), (0.05, 102), (0.0, 102_000)]
)
def test_spare_hypotheses_says_how_close_a_pass_is(q: float, spare: int) -> None:
    assert spare_hypotheses(q, 102, 0.1) == spare
