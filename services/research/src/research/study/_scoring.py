"""用一版评分规则给面板逐格打分，以及由历史分数定分档边界（P4 规格 5.1）。"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from itertools import pairwise
from statistics import quantiles

from quant.factors.panel import PanelRow
from quant.factors.spec import FactorSet
from quant.scorer.model import SCORE_MAX, SCORE_MIN, Band, LoadedScorer
from quant.scorer.score import ScoreResult, score_row
from research.errors import StudyError

__all__ = ["project_rows", "quantile_bands", "score_panel"]


def project_rows(rows: Iterable[PanelRow], factors: FactorSet) -> tuple[PanelRow, ...]:
    """把面板行换成另一版因子集的视角：只留那一版也有、且版本号相同的因子。

    因子的取值由（编号，版本）决定，与它放在哪份因子集里无关，所以同一格数据可以拿去给绑定不同因子集
    的评分规则打分；规则要用而面板里没有的因子，由 `score_panel` 报错。
    """
    known = {(spec.id, spec.version) for spec in factors.factors}
    return tuple(
        replace(
            row,
            factor_set_version=factors.factor_set_version,
            values=tuple(v for v in row.values if (v.factor_id, v.version) in known),
        )
        for row in rows
    )


def score_panel(
    rows: Iterable[PanelRow], scorer: LoadedScorer, factors: FactorSet
) -> tuple[ScoreResult, ...]:
    """正式格逐格打分，与线上同一个函数；小时预览格不算。

    Raises:
        StudyError: 面板里没有规则要用的因子，或因子集版本不符。
    """
    try:
        return tuple(score_row(row, scorer, factors) for row in rows if row.official)
    except ValueError as exc:
        raise StudyError(f"面板打不了分: {exc}") from exc


def quantile_bands(
    scores: Sequence[int], base: Sequence[Band], pctiles: tuple[int, int, int, int], min_cells: int
) -> tuple[Band, ...] | None:
    """按历史分数的四个分位切成五档；名称与代码沿用 `base`。

    归属同预设分档：偏空一侧含上界，偏多一侧含下界，中性两端都不含。
    样本不足、或分数太集中导致有的档是空的，返回 None，由调用方沿用预设分档。
    """
    if len(scores) < max(min_cells, 2):
        return None
    cuts = quantiles(scores, n=100, method="inclusive")
    low, mid_low, mid_high, high = (round(cuts[p - 1]) for p in pctiles)
    starts = (SCORE_MIN, low + 1, mid_low + 1, mid_high, high, SCORE_MAX + 1)
    if any(a >= b for a, b in pairwise(starts)):
        return None
    return tuple(
        band.model_copy(update={"min_score": start, "max_score": following - 1})
        for band, (start, following) in zip(base, pairwise(starts), strict=True)
    )
