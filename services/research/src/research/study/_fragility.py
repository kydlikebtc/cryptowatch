"""定权报告的「脆弱点」：哪些入选项经不起推敲，用实测数字写成句子（P4 规格 5.3）。

只陈述，不影响入选：门槛是事先写死的，看完结果再加一道，和放宽一道是同一种错。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from quant.factors.spec import FactorSet, load_factor_set
from research.study._fit_rules import FitRules
from research.study._fit_sample import Measured
from research.study._rules import StudyRules

__all__ = ["fragile_points", "spare_hypotheses"]


def spare_hypotheses(q_value: float, tested: int, fdr_q: float) -> int:
    """再多检验几个毫无关联的假设，这一项就过不了多重检验了；已经没过的为 0。

    BH 调整后的 q 与假设总数成正比，所以把总数放大到 q 恰好等于门槛为止即可；新假设会挤动别的
    排名，结果略有出入，当作量级看。
    """
    if q_value > fdr_q:
        return 0
    if q_value <= 0:
        return tested * 1_000
    return math.floor(tested * fdr_q / q_value) - tested


def _row(name: str, q: float | None, tested: int, study: StudyRules) -> dict[str, Any]:
    spare = None if q is None else spare_hypotheses(q, tested, study.fdr_q)
    return {"factor_id": name, "q_value": q, "spare_hypotheses": spare}


def _sentences(
    borderline: Sequence[dict[str, Any]], failed: Sequence[dict[str, Any]],
    promoted: Sequence[str], tested: int, study: StudyRules,
) -> list[str]:  # fmt: skip
    said = [study.grading.disclosure]
    if promoted:
        said.append(f"入选项里因归级规则才成为候选的有：{'、'.join(promoted)}。")
    for row in borderline:
        said.append(
            f"{row['factor_id']} 的显著性很临界：共检验 {tested} 个假设，校正后 q = "
            f"{row['q_value']:.3f}，门槛 {study.fdr_q:g}；再多检验约 {row['spare_hypotheses']} 个"
            "无关的假设，它就过不了多重检验。"
        )
    for row in failed:
        said.append(
            f"{row['factor_id']} 没有通过多重检验（q = {row['q_value']:.3f}，门槛 "
            f"{study.fdr_q:g}）；它有明确的先验方向，规则只要求方向一致与单项显著，所以仍入选。"
        )
    return said


def fragile_points(
    winners: Sequence[str], measured: Measured, target_h: int, factors: FactorSet,
    rules: FitRules, study: StudyRules,
) -> dict[str, Any]:  # fmt: skip
    """脆弱点一节；没有入选项时也写归级声明。"""
    tested = measured.n_tested
    rows = [_row(n, measured.q_values.get((n, target_h)), tested, study) for n in winners]
    known = [row for row in rows if row["q_value"] is not None]
    edge = study.fdr_q * rules.borderline_q_share
    borderline = [row for row in known if edge < row["q_value"] <= study.fdr_q]
    failed = [row for row in known if row["q_value"] > study.fdr_q]
    before = {spec.id: spec.history_class for spec in load_factor_set().factors}
    now = {spec.id: spec.history_class for spec in factors.factors}
    promoted = [name for name in winners if now[name] == "A" and before.get(name) != "A"]
    return {
        "sentences": _sentences(borderline, failed, promoted, tested, study),
        "grading_disclosure": study.grading.disclosure,
        "promoted_winners": promoted,
        "borderline": borderline,
        "failed_fdr": failed,
        "winners": rows,
    }
