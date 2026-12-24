"""因子研究报告的正文：每个数字旁边都有样本数与有效样本数，没检验的列出原因。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Final, Literal

from quant.factors.panel import PanelRow
from quant.factors.spec import FactorSet, FactorSpec
from quant.stats.effn import min_detectable_ic
from quant.stats.fdr import bh_adjusted
from research.storage.panels import PanelMeta
from research.study._category import CategoryTest, family_body
from research.study._factor_stats import is_monotonic
from research.study._grading import grade_factors, grading_body
from research.study._rules import StudyRules
from research.study.splits import Split

if TYPE_CHECKING:  # 公开类型定义在 factors.py（签名锁要求），这里只作标注，避免循环导入
    from research.study.factors import FactorCorrelation, FactorStudy

__all__ = ["SegmentResult", "factor_body"]

_NOTES: Final = (
    "IC 是标准化值与未来收益的 Spearman 秩相关；n 是正式格数，"
    "n_eff 按窗口重叠折算（n ÷ 窗口格数）。",
    "t_adj 是 Newey–West 调整后的 t；p 取它与按原假设算的 t 里更保守的一个，"
    "因为因子变化慢时前者会把噪声当成信号（名义 5% 实际约 10%）。",
    "逐月 IC、分年度与分行情的切片只作稳定性参考，没有单独做检验。",
    "parity=proxy 的因子，长历史与线上不是同一口径，结论要打折扣。",
    "持仓量类因子的长历史自 2020-08-04 起才连续，更早的格没有取值。",
    "类别因子单独成一族检验，不计入数值因子的假设个数；首页的总数是两族合计。",
    "归级核对只看口径、类型与历史长度，不看检验结果；级别不改变任何一个因子的取值。",
    "任何入选项必须在留出集上同号才算数。",
)


@dataclass(frozen=True, slots=True)
class SegmentResult:
    """一个区段的研究结果；`n_months` 与 `studies` 一一对应。"""

    segment: Literal["dev", "holdout"]
    rows: Sequence[PanelRow]
    studies: tuple[FactorStudy, ...]
    n_months: tuple[int, ...]
    correlations: tuple[FactorCorrelation, ...]
    clusters: tuple[tuple[str, ...], ...]
    categories: tuple[CategoryTest, ...]

    @property
    def n_category_tested(self) -> int:
        """类别因子一族的假设个数；与 `n_tested` 分开计，两族各自校正。"""
        return sum(test.p is not None for test in self.categories)

    @property
    def n_tested(self) -> int:
        """给出 p 值的「数值因子 × 窗口」个数，即本区段主族的假设个数。"""
        return sum(study.p is not None for study in self.studies)


def _q_values(studies: Sequence[FactorStudy]) -> dict[tuple[str, int], float]:
    tested = [(s.factor_id, s.window_h, s.p) for s in studies if s.p is not None]
    adjusted = bh_adjusted([p for _, _, p in tested])
    return {(key[0], key[1]): q for key, q in zip(tested, adjusted, strict=True)}


def _study_rows(result: SegmentResult) -> list[dict[str, Any]]:
    q_values = _q_values(result.studies)
    rows = []
    for study, months in zip(result.studies, result.n_months, strict=True):
        fields = asdict(study)
        cuts = fields.pop("stability")
        rows.append(
            {
                **fields,
                "q_value": q_values.get((study.factor_id, study.window_h)),
                "n_months": months,
                "min_detectable_ic": min_detectable_ic(study.n_eff),
                "monotonic": is_monotonic([b.avg_ret_pct for b in study.quantiles]),
                "by_year": [cut for cut in cuts if cut["cut"].startswith("year:")],
                "by_regime": [cut for cut in cuts if cut["cut"].startswith("regime:")],
            }
        )
    return rows


def _ic_decay(result: SegmentResult) -> list[dict[str, Any]]:
    """每个因子一条衰减曲线：窗口从短到长的 IC。"""
    curves: dict[str, list[dict[str, Any]]] = {}
    for s in result.studies:
        point = {"window_h": s.window_h, "ic": s.ic, "n": s.n, "n_eff": s.n_eff}
        curves[s.factor_id] = [*curves.get(s.factor_id, []), point]
    return [{"factor_id": factor_id, "curve": curve} for factor_id, curve in curves.items()]


def _coverage(result: SegmentResult, factors: FactorSet) -> list[dict[str, Any]]:
    table = []
    for spec in factors.factors:
        cells = [value for row in result.rows if (value := row.get(spec.id)) is not None]
        usable = sum(v.norm is not None or v.cat is not None for v in cells)
        missing = Counter(v.reason for v in cells if v.reason is not None)
        table.append(
            {"factor_id": spec.id, "cells": len(cells), "usable": usable,
             "missing": dict(missing.most_common())}
        )  # fmt: skip
    return table


def _why_untested(study: FactorStudy, rules: StudyRules) -> str:
    if study.n == 0:
        return "没有同时具备标准化值与标签的格"
    if study.n_eff < rules.min_n_eff_test:
        return f"有效样本数 {study.n_eff:.1f} 低于 {rules.min_n_eff_test}"
    return "取值没有变化或方差算不出来"


def _untested(result: SegmentResult, factors: FactorSet, rules: StudyRules) -> list[dict[str, Any]]:
    listed = [
        {"factor_id": s.factor_id, "window_h": s.window_h, "reason": _why_untested(s, rules)}
        for s in result.studies
        if s.p is None
    ]
    category = "类别因子没有标准化值，不与数值因子同族检验；见 category_family"
    return listed + [
        {"factor_id": spec.id, "window_h": None, "reason": category}
        for spec in factors.factors
        if spec.categories
    ]


def _holdout_checks(results: Sequence[SegmentResult]) -> list[dict[str, Any]] | None:
    """开发区通过检验的项在留出集上是否同号；没开封为 None。"""
    by_segment = {result.segment: result for result in results}
    if "holdout" not in by_segment:
        return None
    held = {(s.factor_id, s.window_h): s for s in by_segment["holdout"].studies}
    checks = []
    for dev in by_segment["dev"].studies:
        if not dev.fdr_pass or dev.ic is None:
            continue
        other = held[dev.factor_id, dev.window_h]
        same = None if other.ic is None else other.ic * dev.ic > 0
        checks.append(
            {"factor_id": dev.factor_id, "window_h": dev.window_h, "dev_ic": dev.ic,
             "holdout_ic": other.ic, "holdout_n": other.n, "holdout_n_eff": other.n_eff,
             "same_sign": same}
        )  # fmt: skip
    return checks


def _about(spec: FactorSpec) -> dict[str, Any]:
    fields = {"history_class", "parity", "prior_sign", "license_cleared", "note"}
    return {"factor_id": spec.id, "label": spec.label, **spec.model_dump(include=fields)}


def _segment_body(result: SegmentResult, factors: FactorSet, rules: StudyRules) -> dict[str, Any]:
    return {
        "cells": len(result.rows),
        "n_hypotheses": result.n_tested,
        "n_passed": sum(study.fdr_pass for study in result.studies),
        "studies": _study_rows(result),
        "ic_decay": _ic_decay(result),
        "not_tested": _untested(result, factors, rules),
        "correlations": [asdict(pair) for pair in result.correlations],
        "clusters": [list(cluster) for cluster in result.clusters],
        "category_family": family_body(result.categories, rules),
        "coverage": _coverage(result, factors),
    }


def factor_body(
    meta: PanelMeta,
    split: Split,
    results: Sequence[SegmentResult],
    factors: FactorSet,
    rules: StudyRules,
    opens: tuple[int, int],
) -> Mapping[str, Any]:
    """报告正文。

    Args:
        opens: 留出集开封次数：（这份数据，全部数据）。面板往后延长会换数据版本，只看前者会漏数。
    """
    return {
        "notes": list(_NOTES),
        "panel": {"panel_id": meta.panel_id, "symbol": meta.symbol, "origin": meta.origin,
                  "factor_set_version": meta.factor_set_version},
        "study_rules": rules.model_dump(mode="json"),
        "split": asdict(split),
        "holdout": {"unsealed": len(results) > 1, "opens_this_data": opens[0],
                    "opens_all_data": opens[1], "checks": _holdout_checks(results)},
        "grading": grading_body(grade_factors(results[0].rows, factors, rules), rules),
        "factors": [_about(spec) for spec in factors.factors],
        "segments": {result.segment: _segment_body(result, factors, rules) for result in results},
    }  # fmt: skip
