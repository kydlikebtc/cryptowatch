"""定权要用的全部测量：开发区样本、「因子 × 窗口」的整体结果、各测试窗的 IC、相关簇。

只经过 `SealedData` 取数，读不到留出集。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Final

from common.logging import get_logger
from quant.factors.panel import PanelRow
from quant.factors.spec import FactorSet, FactorSpec
from quant.stats.fdr import bh_adjusted
from research.errors import StudyError
from research.study._factor_stats import norms_of, rank_correlations
from research.study._labels import GridSample, load_grid
from research.study._rules import StudyRules
from research.study._sealed import SealedData
from research.study.factors import (
    FactorCorrelation,
    FactorStudy,
    correlation_clusters,
    study_factor,
)
from research.study.splits import Fold

__all__ = ["FitSample", "Measured", "core_candidates", "load_sample", "measure", "winner_clusters"]

_log = get_logger(__name__)
CORE_CLASS: Final = "A"
StudyKey = tuple[str, int]
"""（因子，窗口）。"""


@dataclass(frozen=True, slots=True)
class FitSample:
    """开发区的样本。

    Attributes:
        rows: 正式格面板行，升序。
        grid: 各窗口的标签与行情状态。
        norms: 核心层候选因子 → 格 → 标准化值。
    """

    rows: Sequence[PanelRow]
    grid: GridSample
    norms: Mapping[str, Mapping[int, float]]


@dataclass(frozen=True, slots=True)
class Measured:
    """全部检验结果。

    Attributes:
        pooled: （因子，窗口）→ 整个开发区上的结果，`fdr_pass` 已按全体假设填好。
        q_values: （因子，窗口）→ BH 调整后的 p；没检验的不在里面。
        folds: 因子 → 各测试窗上的结果（主目标窗口）。
    """

    pooled: Mapping[StudyKey, FactorStudy]
    q_values: Mapping[StudyKey, float]
    folds: Mapping[str, tuple[FactorStudy, ...]]

    @property
    def n_tested(self) -> int:
        """检验了多少个假设：给出 p 的「因子 × 窗口」。各测试窗的 IC 只看符号，不算检验。"""
        return len(self.q_values)

    def at(self, window_h: int) -> dict[str, FactorStudy]:
        """一个窗口上各因子的结果。"""
        return {factor_id: s for (factor_id, h), s in self.pooled.items() if h == window_h}


def core_candidates(factors: FactorSet) -> tuple[FactorSpec, ...]:
    """核心层候选：全部 A 级因子（含先验方向为 0 的），顺序同因子集。"""
    return tuple(spec for spec in factors.factors if spec.history_class == CORE_CLASS)


def load_sample(
    data: SealedData, panel_id: str, factors: FactorSet, rules: StudyRules, windows: Sequence[int]
) -> FitSample:
    """读开发区的面板与行情。

    Raises:
        StudyError: 开发区里没有面板数据。
    """
    start, end = data.split.dev_from_ms, data.split.dev_to_ms
    rows = tuple(row for row in data.rows(panel_id, start, end) if row.official)
    if not rows:
        raise StudyError(f"面板 {panel_id} 在 [{start}, {end}] 里没有数据；先续算面板")
    norms = {spec.id: norms_of(spec.id, rows) for spec in core_candidates(factors)}
    _log.info("fit_sample_loaded", panel_id=panel_id, cells=len(rows), from_ms=rows[0].ts_ms,
              to_ms=rows[-1].ts_ms, usable={k: len(v) for k, v in norms.items()})  # fmt: skip
    return FitSample(rows, load_grid(data, rules, windows, start, end), norms)


def _pooled(sample: FitSample) -> dict[StudyKey, FactorStudy]:
    return {
        (factor_id, window_h): study_factor(
            factor_id, sample.rows, labels, window_h, "dev", sample.grid.above
        )
        for factor_id in sample.norms
        for window_h, labels in sample.grid.labels.items()
    }


def _fold_studies(
    sample: FitSample, folds: Sequence[Fold], target_h: int
) -> dict[str, tuple[FactorStudy, ...]]:
    """每折只喂测试窗内的面板行，标签照旧从整段里查。"""
    labels, above = sample.grid.labels[target_h], sample.grid.above
    windows = [
        [row for row in sample.rows if fold.test_from_ms <= row.ts_ms <= fold.test_to_ms]
        for fold in folds
    ]
    return {
        factor_id: tuple(
            study_factor(factor_id, rows, labels, target_h, "dev", above) for rows in windows
        )
        for factor_id in sample.norms
    }


def measure(sample: FitSample, folds: Sequence[Fold], target_h: int, fdr_q: float) -> Measured:
    """算全部「因子 × 窗口」，一起做 BH；再逐折算主目标窗口的 IC。"""
    pooled = _pooled(sample)
    p_values = {key: study.p for key, study in pooled.items() if study.p is not None}
    adjusted = bh_adjusted(tuple(p_values.values()))
    q_values = dict(zip(p_values, adjusted, strict=True))
    judged = {k: replace(s, fdr_pass=q_values.get(k, 1.0) <= fdr_q) for k, s in pooled.items()}
    _log.info("fit_measured", studies=len(pooled), tested=len(q_values), folds=len(folds),
              fdr_passed=sum(study.fdr_pass for study in judged.values()))  # fmt: skip
    return Measured(judged, q_values, _fold_studies(sample, folds, target_h))


def winner_clusters(
    sample: FitSample, winners: Sequence[str], factors: FactorSet, rules: StudyRules
) -> tuple[tuple[FactorCorrelation, ...], tuple[tuple[str, ...], ...]]:
    """入选因子之间的相关与相关簇。

    只在入选因子里聚类：两个因子若只是都和某个落选因子相关，不该因此被并到一起。
    """
    columns = {factor_id: sample.norms[factor_id] for factor_id in winners}
    pairs = tuple(FactorCorrelation(*f) for f in rank_correlations(columns, rules.min_corr_n))
    return pairs, correlation_clusters(pairs, factors, threshold=rules.cluster_rho)
