"""契约样例与服务对拍：规则文案、每行候选的得分与文字、两所比对，都必须是服务真会下发的那些。

契约包不能依赖服务，样例的文案只能另写一份；这里保证它不会与线上走样。
"""

from __future__ import annotations

import dataclasses

import pytest

from contract import SqueezeCandidate
from contract.samples import SAMPLE_RULES, build_squeeze_block
from squeeze.candidate import Facts, score_facts
from squeeze.merge import merge_dual
from squeeze.rules import load_rules

SAMPLE = build_squeeze_block()
RULES = load_rules()


def _scored(row: SqueezeCandidate) -> SqueezeCandidate:
    """拿样例行里的测量值重新走一遍评分；双所字段与进入阶段的时刻由后面的步骤填，这里照抄。"""
    measured = {
        f.name: getattr(row, f.name) for f in dataclasses.fields(Facts) if f.name != "spot_known"
    }
    fresh = score_facts(Facts(**measured, spot_known=True), RULES, updated_ms=row.updated_ms)
    later = ("is_dual", "cross_tag", "cross_prio", "peer_score", "peer_stage", "stage_entered_ms")
    return fresh.model_copy(update={name: getattr(row, name) for name in later})


def test_the_sample_rules_are_the_current_rule_file() -> None:
    assert SAMPLE_RULES == RULES


@pytest.mark.parametrize("row", SAMPLE.candidates, ids=lambda c: f"{c.exchange}-{c.sym}")
def test_a_sample_candidate_is_what_the_service_scores(row: SqueezeCandidate) -> None:
    assert row == _scored(row)


def test_the_sample_pairs_are_what_the_service_merges() -> None:
    merged = merge_dual(SAMPLE.candidates, RULES)
    assert SAMPLE.dual == merged.dual
    assert SAMPLE.unpaired == merged.unpaired
    assert {(c.exchange, c.sym): c for c in SAMPLE.candidates} == {
        (c.exchange, c.sym): c for c in merged.candidates
    }
