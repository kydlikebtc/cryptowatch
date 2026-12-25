"""契约样例与服务对拍：评分样例里的说明句、预设方向与因子集，就是服务会下发的那些。"""

from __future__ import annotations

from contract.samples import build_score_block
from market.p4.panel_job import load_factors
from market.p4.score_evidence import honest_notes
from quant.scorer.score import disclosure_notes

from .scorer_rig import FACTORS, LIVE

SAMPLE = build_score_block()


def test_the_notes_are_word_for_word_what_the_service_sends() -> None:
    notes = disclosure_notes(LIVE, FACTORS, has_shadow=SAMPLE.shadow is not None)
    assert SAMPLE.live.scorer_version == LIVE.rules.scorer_version
    assert SAMPLE.disclosure.notes == honest_notes(
        notes, len(LIVE.rules.notes.base), SAMPLE.live.evidence, LIVE.rules.target_h
    )


def test_the_table_and_both_versions_name_their_factor_sets() -> None:
    panel = load_factors(None)
    assert SAMPLE.factor_set_version == panel.factor_set_version
    assert SAMPLE.live.factor_set_version == LIVE.rules.factor_set_version
    assert {row.id: row.prior_sign for row in SAMPLE.factors} == {
        spec.id: spec.prior_sign for spec in panel.factors
    }
