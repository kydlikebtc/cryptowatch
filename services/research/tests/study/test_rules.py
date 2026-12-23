"""研究规则文件：内容有误要在读入时就说清楚，不许带着坏阈值往下算。"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from importlib import resources
from typing import Any

import pytest

from quant.outcomes import load_outcome_rules
from quant.rules import parse_json
from research.errors import StudyError
from research.study import _rules
from research.study._rules import DEFAULT_STUDY_FILE, study_rules

RAW: Mapping[str, Any] = parse_json(
    resources.files("research.study").joinpath("rules", DEFAULT_STUDY_FILE).read_bytes(),
    name=DEFAULT_STUDY_FILE,
)


@pytest.fixture
def patched(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[Mapping[str, Any]], None]]:
    """换掉读到的内容；前后都清缓存，免得影响别的测试。"""

    def use(data: Mapping[str, Any]) -> None:
        study_rules.cache_clear()
        monkeypatch.setattr(_rules, "parse_json", lambda _raw, name: data)

    yield use
    study_rules.cache_clear()


def test_packaged_rules_follow_the_spec() -> None:
    rules = study_rules()
    assert rules.fdr_q == 0.1
    assert rules.cluster_rho == 0.7
    assert rules.regime_ma_days == 55
    assert rules.label.min_coverage == load_outcome_rules().min_coverage_pct / 100
    assert study_rules() is rules


@pytest.mark.parametrize(
    "change",
    [{"fdr_q": 0}, {"fdr_q": 1}, {"min_bucket_n": 0}, {"typo": 1}, {"label": {"venue": "x"}},
     {"one_sided_share_pct": 40}],
)  # fmt: skip
def test_invalid_rules_are_rejected(
    patched: Callable[[Mapping[str, Any]], None], change: dict[str, Any]
) -> None:
    patched({**RAW, **change})
    with pytest.raises(StudyError, match="研究规则文件有误"):
        study_rules()


def test_unreadable_rules_are_a_study_error(monkeypatch: pytest.MonkeyPatch) -> None:
    study_rules.cache_clear()
    monkeypatch.setattr(_rules, "DEFAULT_STUDY_FILE", "missing.json")
    with pytest.raises(StudyError, match="研究规则文件有误"):
        study_rules()
    study_rules.cache_clear()
