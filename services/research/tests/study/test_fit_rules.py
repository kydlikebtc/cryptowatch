"""定权规则文件：数字与规格一致，写错的文件进不来。"""

from __future__ import annotations

import json
from importlib import resources
from typing import Any

import pytest

from research.errors import StudyError
from research.study import _fit_rules
from research.study._fit_rules import DEFAULT_FIT_FILE, fit_rules, parse_fit_rules


def _raw() -> dict[str, Any]:
    text = resources.files("research.study").joinpath("rules", DEFAULT_FIT_FILE).read_text("utf-8")
    data: dict[str, Any] = json.loads(text)
    return data


def test_defaults_are_the_documented_ones() -> None:
    rules = fit_rules()
    screen = rules.screen
    assert (screen.min_same_sign_share, screen.min_abs_t, screen.min_n_eff) == (0.7, 2.0, 250)
    assert not screen.fdr_for_all
    assert rules.family_shrink == 0.5
    assert rules.min_train_days == 2 * 365
    assert (rules.train_months, rules.test_months) == (12, 3)
    assert rules.aux_windows_h == (4, 72)
    assert rules.band_pctiles == (10, 30, 70, 90)
    assert rules.base_scorer == "scorer_v0_1"


def test_notes_say_what_was_fitted_and_what_was_not() -> None:
    notes = fit_rules().notes
    said = notes.trained.format(start="2021-01-01", end="2025-01-01", hypotheses=78)
    assert said == (
        "权重由 2021-01-01 至 2025-01-01 的历史数据拟合，检验了 78 个假设；"
        "历史上有效不保证以后有效。"
    )
    assert "没有经过回测" in notes.satellite.format(points=20)
    assert "10 / 30" in notes.bands.format(pctiles="10 / 30 / 70 / 90")


@pytest.mark.parametrize(
    "change",
    [
        {"family_shrink": 1.5},
        {"aux_windows_h": [4, 6]},
        {"aux_windows_h": [72, 4]},
        {"band_pctiles": [10, 30, 30, 90]},
        {"band_pctiles": [10, 30, 70]},
        {"typo": 1},
        {"notes": {"trained": "{nope}", "satellite": "x", "bands": "x"}},
    ],
)
def test_bad_files_are_refused(change: dict[str, Any]) -> None:
    with pytest.raises(StudyError, match="定权规则文件有误"):
        parse_fit_rules(json.dumps(_raw() | change).encode())


def test_unreadable_file_is_a_study_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_fit_rules, "DEFAULT_FIT_FILE", "missing.json")
    fit_rules.cache_clear()
    with pytest.raises(StudyError, match="定权规则文件有误"):
        fit_rules()
    fit_rules.cache_clear()
