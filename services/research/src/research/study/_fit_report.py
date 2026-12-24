"""定权报告的正文：每个候选因子为什么有分、为什么没分，对照组，以及新版本的样本内表现。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Final

from quant.factors.spec import FactorSet, FactorSpec
from quant.scorer.model import LoadedScorer
from quant.stats.effn import min_detectable_ic
from research.storage.panels import PanelMeta
from research.study._controls import ControlResult, ControlSetup, run_controls
from research.study._fit_rules import FitRules
from research.study._fit_sample import FitSample, Measured
from research.study._fragility import fragile_points
from research.study._rules import StudyRules
from research.study._scoring import score_panel
from research.study.evaluate import evaluate_scores
from research.study.factors import FactorCorrelation, FactorStudy
from research.study.splits import Fold, Split

if TYPE_CHECKING:  # 公开类型定义在 fit.py（签名锁要求），这里只作标注，避免循环导入
    from research.study.fit import Screening

__all__ = ["FitFindings", "FitOutcome", "fit_body"]

_NOTES: Final = (
    "只用了开发区；留出集没有读。新版本的留出集核对要另外运行 eval scorer --unseal-holdout。",
    "没过准入门槛的因子权重就是 0，原因逐条列在 factors 里。",
    "|t| 门槛对变化慢的因子偏松（名义 5% 的检验，噪声模拟里实际误报 5%–12%），"
    "所以每个因子同时给出更保守的 p 与多重检验结果；"
    "passed_without_fdr 是过了门槛但没过多重检验的入选因子，要多打折扣。",
    "各测试窗的 IC 只用来数符号，没有单独检验，不计入假设个数。",
    "对照组只作比较、不上线：因子是看过整个开发区后选的，icir / equal / ridge 三组都偏乐观；"
    "prior 是预先写死的先验权重，没有这个问题。",
    "in_sample 一节是新版本在训练数据上的表现，只能证明实现没接错，不能当证据。",
    "parity=proxy 的因子，长历史与线上不是同一口径，结论要打折扣。",
)


@dataclass(frozen=True, slots=True)
class FitFindings:
    """定权过程的全部中间结果。"""

    meta: PanelMeta
    split: Split
    folds: Sequence[Fold]
    sample: FitSample
    measured: Measured
    screened: Sequence[Screening]
    correlations: Sequence[FactorCorrelation]
    clusters: Sequence[Sequence[str]]
    target_h: int


@dataclass(frozen=True, slots=True)
class FitOutcome:
    """产出。`scorer` 与 `problem` 恰有一个有值。

    Attributes:
        scorer: 新版本；没产出为 None。
        file: 产物目录里的文件名。
        problem: 没产出新版本的原因。
        band_note: 分档沿用预设边界的原因；按历史分布定好了为 None。
    """

    scorer: LoadedScorer | None = None
    file: str | None = None
    problem: str | None = None
    band_note: str | None = None


def _window_row(study: FactorStudy, q_value: float | None) -> dict[str, Any]:
    return {
        "window_h": study.window_h, "n": study.n, "n_eff": study.n_eff,
        "min_detectable_ic": min_detectable_ic(study.n_eff), "ic": study.ic,
        "t_adj": study.t_adj, "p": study.p, "q_value": q_value, "fdr_pass": study.fdr_pass,
    }  # fmt: skip


def _factor_row(
    spec: FactorSpec, item: Screening, found: FitFindings, weight: int
) -> dict[str, Any]:
    measured = found.measured
    main = measured.pooled[spec.id, found.target_h]
    about = spec.model_dump(include={"family", "label", "prior_sign", "parity", "license_cleared"})
    windows = [
        _window_row(study, measured.q_values.get(key))
        for key, study in measured.pooled.items()
        if key[0] == spec.id
    ]
    folds = [
        {"test_from_ms": fold.test_from_ms, "test_to_ms": fold.test_to_ms, "n": study.n,
         "n_eff": study.n_eff, "ic": study.ic}
        for fold, study in zip(found.folds, measured.folds[spec.id], strict=True)
    ]  # fmt: skip
    return {
        "factor_id": spec.id, **about, "weight": weight, "passed": item.passed,
        "reasons": list(item.reasons), "sign": item.sign, "icir": item.icir,
        "ic_monthly_mean": main.ic_monthly_mean, "ic_monthly_std": main.ic_monthly_std,
        "autocorr_1": main.autocorr_1, "windows": windows, "folds": folds,
        "stability": [asdict(cut) for cut in main.stability],
    }  # fmt: skip


def _control_setup(
    found: FitFindings, base: LoadedScorer, factors: FactorSet, rules: FitRules, study: StudyRules
) -> ControlSetup:
    specs = factors.by_id()
    return ControlSetup(
        norms=found.sample.norms, labels=found.sample.grid.labels[found.target_h],
        window_h=found.target_h,
        signs={s.factor_id: s.sign for s in found.screened if s.passed},
        family={spec.id: spec.family for spec in factors.factors}, clusters=found.clusters,
        prior={
            w.factor: float(w.weight * w.sign) for w in base.rules.weights
            if w.layer == "core" and w.weight > 0 and specs[w.factor].license_cleared
        },
        min_coverage=base.rules.min_coverage, shrink=rules.family_shrink,
        penalty=rules.ridge_penalty, min_month_n=study.min_month_n,
    )  # fmt: skip


def _control_row(result: ControlResult) -> dict[str, Any]:
    return {**asdict(result), "min_detectable_ic": min_detectable_ic(result.n_eff)}


def _in_sample(
    found: FitFindings, scorers: Mapping[str, LoadedScorer | None], factors: FactorSet
) -> dict[str, Any]:
    """新版本与底稿在训练数据上的分数表现。"""
    labels = found.sample.grid.labels[found.target_h]
    return {
        role: asdict(evaluate_scores(
            score_panel(found.sample.rows, scorer, factors), labels, found.target_h, "dev"
        ))
        for role, scorer in scorers.items() if scorer is not None
    }  # fmt: skip


def _outcome_row(outcome: FitOutcome) -> dict[str, Any]:
    if outcome.scorer is None:
        return {"produced": False, "reason": outcome.problem}
    rules = outcome.scorer.rules
    return {
        "produced": True, "file": outcome.file, "scorer_version": rules.scorer_version,
        "config_hash": outcome.scorer.config_hash, "status": rules.status,
        "bands": [band.model_dump() for band in rules.bands], "band_note": outcome.band_note,
        "use": "先作影子版本并行；晋升条件见规格 5.4，不会自动上线",
    }  # fmt: skip


def fit_body(
    found: FitFindings, outcome: FitOutcome, base: LoadedScorer, factors: FactorSet,
    rules: FitRules, study: StudyRules,
) -> Mapping[str, Any]:  # fmt: skip
    """报告正文。没产出新版本时权重一栏全为 0，其余照写。"""
    weights = {} if outcome.scorer is None else outcome.scorer.rules.weight_of()
    specs = factors.by_id()
    rows = [
        _factor_row(specs[item.factor_id], item, found,
                    weights[item.factor_id].weight if item.factor_id in weights else 0)
        for item in found.screened
    ]  # fmt: skip
    main = found.measured.at(found.target_h)
    winners = [item.factor_id for item in found.screened if item.passed]
    controls = run_controls(_control_setup(found, base, factors, rules, study), found.folds)
    return {
        "notes": list(_NOTES),
        "fragile": fragile_points(winners, found.measured, found.target_h, factors, rules, study),
        "outcome": _outcome_row(outcome),
        "panel": {"panel_id": found.meta.panel_id, "symbol": found.meta.symbol,
                  "origin": found.meta.origin, "factor_set_version": factors.factor_set_version},
        "fit_rules": rules.model_dump(mode="json"),
        "study_rules": study.model_dump(mode="json"),
        "target_h": found.target_h,
        "split": asdict(found.split),
        "passed": winners,
        "passed_without_fdr": [name for name in winners if not main[name].fdr_pass],
        "watchlist": [row["factor_id"] for row in rows if row["weight"] == 0],
        "factors": rows,
        "correlations": [asdict(pair) for pair in found.correlations],
        "clusters": [list(cluster) for cluster in found.clusters],
        "controls": [_control_row(result) for result in controls],
        "in_sample": _in_sample(found, {"new": outcome.scorer, "base": base}, factors),
    }  # fmt: skip
