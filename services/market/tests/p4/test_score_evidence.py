"""证据进评分块：结论原样转、没有的给 None、读不到不影响评分，以及说明句的改写。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from contract import FactorRow
from market.p4.score_evidence import (
    evidence_note,
    factor_evidence,
    honest_notes,
    read_evidence,
    scorer_evidence,
)
from quant.evidence import DEFAULT_EVIDENCE_FILE, load_evidence
from quant.rules import read_rules
from quant.scorer.model import load_scorer

from .scorer_rig import FACTORS, LIVE, logged

EVIDENCE = load_evidence()


def test_a_missing_or_broken_file_is_only_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("ERROR", logger="market.p4.score_evidence"):
        assert read_evidence(tmp_path) is None
    assert logged(caplog, "score_evidence_unavailable")["external"] is True
    (tmp_path / DEFAULT_EVIDENCE_FILE).write_text("{}", encoding="utf-8")
    assert read_evidence(tmp_path) is None
    broken = {**read_rules(DEFAULT_EVIDENCE_FILE), "to_ms": EVIDENCE.dev_end_ms + 1}
    (tmp_path / DEFAULT_EVIDENCE_FILE).write_text(json.dumps(broken), encoding="utf-8")
    assert read_evidence(tmp_path) is None  # 越过开发区终点的证据不收


def test_every_conclusion_is_passed_on_unchanged() -> None:
    for factor_id, found in EVIDENCE.factors.items():
        sent = factor_evidence(EVIDENCE, factor_id)
        assert sent is not None
        assert sent.model_dump() == found.model_dump()
    for version, scorer in EVIDENCE.scorers.items():
        view = scorer_evidence(EVIDENCE, version)
        assert view is not None
        assert view.model_dump() == {
            **scorer.model_dump(), "from_ms": EVIDENCE.from_ms, "to_ms": EVIDENCE.to_ms,
            "run_id": EVIDENCE.run_id, "data_hash": EVIDENCE.data_hash,
        }  # fmt: skip


def test_what_is_not_in_the_file_stays_unknown() -> None:
    assert factor_evidence(EVIDENCE, "S_wave_phase") is None
    assert factor_evidence(None, "F_zspot_24h") is None
    assert scorer_evidence(EVIDENCE, "scorer_v9_9") is None
    assert scorer_evidence(None, "scorer_v0_1") is None
    assert "evidence" in FactorRow.model_fields


# ---------------------------------------------------------------- 说明句
def test_the_live_version_says_it_was_tested_and_found_nothing() -> None:
    note = evidence_note(scorer_evidence(EVIDENCE, "scorer_v0_1"), 24)
    assert note == (
        "用 2020-01-01 至 2025-07-28 的历史检验过：分数与之后的涨跌没有可靠的关系，"
        "和一直给 0 分没有明显区别（24 小时秩相关 0.011，t 值 0.73）。"
    )


def test_a_version_fitted_on_the_same_history_is_called_in_sample() -> None:
    note = evidence_note(scorer_evidence(EVIDENCE, "scorer_v1_0"), 24)
    assert "同向" in note
    assert note.endswith("属于样本内的数字，偏乐观。")


def test_other_verdicts_and_absent_numbers_have_their_own_words() -> None:
    found = scorer_evidence(EVIDENCE, "scorer_v0_1")
    assert found is not None
    opposite = evidence_note(found.model_copy(update={"verdict": "opposite"}), 24)
    assert "方向相反" in opposite
    thin = found.model_copy(update={"verdict": "insufficient", "windows": ()})
    assert evidence_note(thin, 24).endswith("样本不够，得不出结论。")
    assert "秩相关" not in evidence_note(found, 12)  # 没有这个窗口就不给数字
    assert evidence_note(None, 24) == "没有读到这一版在长历史上的检验结论。"


def test_the_outdated_half_sentence_is_replaced_without_touching_the_rules_file() -> None:
    notes = LIVE.rules.notes
    assert "没有经过回测" in notes.base[0]
    sent = honest_notes((*notes.base, notes.proxy), len(notes.base), None, 24)
    assert not any("没有经过回测" in line for line in sent)
    assert sent[0] == (
        "权重与方向是预设的，不是由回测定的；分数是各因子按预设方向的合计，不代表历史胜率。"
    )
    assert sent[1:] == (evidence_note(None, 24), notes.proxy)
    assert load_scorer("scorer_v0_1", FACTORS).config_hash == "05991043542c"
