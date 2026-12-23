"""用一版评分规则给面板逐格打分，以及由历史分数定分档边界（P4 规格 5.1）。"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from itertools import pairwise
from statistics import quantiles

from quant.factors.panel import PanelRow
from quant.factors.spec import FactorSet
from quant.scorer.model import SCORE_MAX, SCORE_MIN, Band, LoadedScorer
from quant.scorer.score import ScoreResult, score_row
from research.errors import StudyError

__all__ = ["quantile_bands", "score_panel"]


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
