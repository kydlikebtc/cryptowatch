"""给定好权重的新规则补上出处、披露句与按历史分数定的分档。"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence

from common.logging import get_logger
from quant.factors.spec import FactorSet
from quant.scorer.model import Holdout, LoadedScorer, Provenance, ScorerRules
from quant.stats.effn import overlap_n_eff
from research.study._fit_rules import FitNotes, FitRules
from research.study._fit_sample import FitSample
from research.study._scoring import quantile_bands, score_panel
from research.study.report import ReportHead
from research.study.splits import Split

__all__ = ["complete_rules", "provenance_of"]

_log = get_logger(__name__)


def _day(ts_ms: int) -> str:
    return f"{dt.datetime.fromtimestamp(ts_ms / 1000, dt.UTC):%Y-%m-%d}"


def provenance_of(
    run_id: str, head: ReportHead, split: Split, target_h: int, now_ms: int
) -> Provenance:
    """训练出处；有效样本数按主目标窗口折算，留出集一律记「未核对」。"""
    return Provenance(
        run_id=run_id, data_hash=head.data_hash, train_from_ms=split.dev_from_ms,
        train_to_ms=split.dev_to_ms, n_bars=head.n_bars,
        n_eff=int(overlap_n_eff(head.n_bars, target_h)), hypotheses_tested=head.n_hypotheses,
        holdout=Holdout(checked=False), generated_ms=now_ms,
    )  # fmt: skip


def _base_notes(
    notes: FitNotes, origin: Provenance, draft: ScorerRules, market: str | None
) -> tuple[str, ...]:
    """回测定权版的固定披露句（规格 12.3）；行情不够覆盖牛熊时加一句说明。"""
    points = sum(item.weight for item in draft.weights if item.layer == "satellite")
    said = (
        notes.trained.format(start=_day(origin.train_from_ms), end=_day(origin.train_to_ms),
                             hypotheses=origin.hypotheses_tested),
        notes.satellite.format(points=points),
    )  # fmt: skip
    return said if market is None else (*said, f"训练区间的行情：{market}")


def _scores(draft: ScorerRules, sample: FitSample, factors: FactorSet) -> list[int]:
    """训练期每格的分数；分数与分档边界无关，所以可以先打分再定边界。"""
    results = score_panel(sample.rows, LoadedScorer(draft, config_hash=""), factors)
    return [result.score for result in results if result.score is not None]


def _with_bands(
    draft: ScorerRules, scores: Sequence[int], rules: FitRules
) -> tuple[ScorerRules, str | None]:
    bands = quantile_bands(scores, draft.bands, rules.band_pctiles, rules.min_band_cells)
    if bands is None:
        why = f"训练期只有 {len(scores)} 格有分数，或分数太集中：分档沿用预设边界"
        _log.warning("fit_bands_kept", scored=len(scores), min_cells=rules.min_band_cells)
        return draft, why
    said = rules.notes.bands.format(pctiles=" / ".join(map(str, rules.band_pctiles)))
    notes = draft.notes.model_copy(update={"base": (*draft.notes.base, said)})
    return draft.model_copy(update={"bands": bands, "notes": notes}), None


def complete_rules(
    draft: ScorerRules, origin: Provenance, sample: FitSample, factors: FactorSet,
    rules: FitRules, market: str | None,
) -> tuple[ScorerRules, str | None]:  # fmt: skip
    """补全规则；返回（规则，分档沿用预设的原因——按历史分布定好了为 None）。"""
    base = _base_notes(rules.notes, origin, draft, market)
    noted = draft.model_copy(
        update={
            "provenance": origin,
            "notes": draft.notes.model_copy(update={"base": base}),
        }
    )
    return _with_bands(noted, _scores(noted, sample, factors), rules)
