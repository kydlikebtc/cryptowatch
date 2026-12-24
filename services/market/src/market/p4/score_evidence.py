"""长历史检验的结论放进评分块，以及由它生成的那句说明（P6 规格 3.2）。

结论来自随规则目录发布的 `evidence_v1.json`，行情服务只读、不重算。读不到只记日志：评分照出，
页面上对应的位置显示未知，而不是假装检验过。

**为什么在这里改写规则文件里的句子**：评分规则的说明写着「没有经过回测」，那是定规则时的实情；现在
已经用长历史检验过了。句子写在规则文件里，而 `config_hash` 是整份文件的指纹，改一个字就等于换了一版
评分，线上的历史曲线会断开、重新计天数。所以文件不动，只在下发之前换掉这半句，再补一句检验结果。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from common.logging import get_logger
from contract import EvidenceWindow, FactorEvidence, ScorerEvidence
from quant.evidence import DEFAULT_EVIDENCE_FILE, Evidence, load_evidence
from quant.evidence import EvidenceWindow as FileWindow

__all__ = ["evidence_note", "factor_evidence", "honest_notes", "read_evidence", "scorer_evidence"]

_log = get_logger(__name__)
_MS_PER_S: Final = 1000
_OUTDATED: Final = "没有经过回测"
_CURRENT: Final = "不是由回测定的"
_NOTE_MISSING: Final = "没有读到这一版在长历史上的检验结论。"
_IN_SAMPLE: Final = "权重就是在这段历史上定的，属于样本内的数字，偏乐观。"


def read_evidence(rules_dir: Path | None) -> Evidence | None:
    """启动时读一次；读不到或内容有误返回 None 并记日志，不影响评分。"""
    path = None if rules_dir is None else rules_dir / DEFAULT_EVIDENCE_FILE
    try:
        return load_evidence(path)
    except Exception as exc:
        _log.exception("score_evidence_unavailable", external=rules_dir is not None,
                       error=type(exc).__name__)  # fmt: skip
        return None


def _windows(windows: Sequence[FileWindow]) -> tuple[EvidenceWindow, ...]:
    return tuple(EvidenceWindow.model_validate(item.model_dump()) for item in windows)


def factor_evidence(evidence: Evidence | None, factor_id: str) -> FactorEvidence | None:
    """一个因子的结论；文件里没有它（没有长历史、或规则不看它）为 None。"""
    found = None if evidence is None else evidence.factors.get(factor_id)
    if found is None:
        return None
    return FactorEvidence(verdict=found.verdict, windows=_windows(found.windows))


def scorer_evidence(evidence: Evidence | None, version: str) -> ScorerEvidence | None:
    """一版评分的结论；没有检验过为 None。"""
    found = None if evidence is None else evidence.scorers.get(version)
    if evidence is None or found is None:
        return None
    return ScorerEvidence(
        from_ms=evidence.from_ms, to_ms=evidence.to_ms, run_id=evidence.run_id,
        data_hash=evidence.data_hash, verdict=found.verdict, windows=_windows(found.windows),
        in_sample=found.in_sample,
    )  # fmt: skip


# ---------------------------------------------------------------- 说明文字
def _day(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / _MS_PER_S, UTC).strftime("%Y-%m-%d")


def _finding(found: ScorerEvidence) -> str:
    match found.verdict:
        case "supports":
            return "分数与之后的涨跌同向，统计上显著"
        case "opposite":
            return "分数与之后的涨跌方向相反，统计上显著"
        case "not_significant":
            return "分数与之后的涨跌没有可靠的关系，和一直给 0 分没有明显区别"
        case "insufficient":
            return "样本不够，得不出结论"


def evidence_note(found: ScorerEvidence | None, target_h: int) -> str:
    """一句话说清这一版检验出了什么。

    Args:
        target_h: 评分瞄准的收益窗口；数字只引用这一个窗口的，全部窗口在页面的表里。
    """
    if found is None:
        return _NOTE_MISSING
    numbers = next(
        (f"（{w.window_h} 小时秩相关 {w.ic:.3f}，t 值 {w.t_adj:.2f}）"
         for w in found.windows if w.window_h == target_h), "",
    )  # fmt: skip
    span = f"用 {_day(found.from_ms)} 至 {_day(found.to_ms)} 的历史检验过"
    note = f"{span}：{_finding(found)}{numbers}。"
    return note + _IN_SAMPLE if found.in_sample else note


def honest_notes(
    notes: Sequence[str], n_base: int, found: ScorerEvidence | None, target_h: int
) -> tuple[str, ...]:
    """规则文件携带的说明 → 下发的说明：换掉过时的半句，在基本说明之后补上检验结果。

    Args:
        n_base: 前几句是基本说明（其余按条件追加，见 `quant.scorer.score.disclosure_notes`）。
    """
    current = [note.replace(_OUTDATED, _CURRENT) for note in notes]
    return (*current[:n_base], evidence_note(found, target_h), *current[n_base:])
