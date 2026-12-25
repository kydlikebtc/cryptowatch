"""把评分结果拼成 `score` 块的各节（规格 9.1 / P6 1.8）：纯函数，不读库、不碰时钟。"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from statistics import quantiles
from typing import Final

from contract import (
    MAX_SCORE_REPLAYED,
    MAX_TOP_FACTORS,
    Disclosure,
    DisclosureIc,
    DisclosureSample,
    FactorRow,
    ScoreConflict,
    ScorePoint,
    ScoreRange,
    ScoreView,
    TopFactor,
    TrainedSpan,
)
from market.p4.score_evidence import factor_evidence, honest_notes, scorer_evidence
from market.p4.score_rules import BoundScorer
from market.p4.storage import ScoreRecord
from quant.evidence import Evidence
from quant.factors.panel import PanelRow
from quant.factors.spec import FactorSpec, FactorValue
from quant.scorer.model import LoadedScorer
from quant.scorer.score import (
    Contribution,
    ScoreResult,
    disclosure_notes,
    top_contributions,
)
from quant.series import DAY_MS

__all__ = ["disclosure", "factor_rows", "history_points", "replayed_points", "score_range", "view"]

_DECILES: Final = 10
_RANGE_DIGITS: Final = 1
_NO_SCORE_LABEL: Final = "数据不足"


def view(result: ScoreResult, bound: BoundScorer, evidence: Evidence | None) -> ScoreView:
    """一版评分在正式格上的结果。"""
    rules, specs = bound.scorer.rules, bound.factors.by_id()
    labels = {band.code: band.label for band in rules.bands}
    origin = rules.provenance
    return ScoreView(
        scorer_version=result.scorer_version, config_hash=result.config_hash,
        status=rules.status, score=result.score, band=result.band,
        band_label=_NO_SCORE_LABEL if result.band is None else labels[result.band],
        coverage=result.coverage, core_coverage=result.core_coverage,
        n_used=result.n_used, n_total=result.n_total,
        top=tuple(
            TopFactor(factor_id=c.factor_id, label=specs[c.factor_id].label, points=c.points)
            for c in top_contributions(result, MAX_TOP_FACTORS)
            if c.points is not None
        ),
        conflict=ScoreConflict(active=result.conflict.active, reason=result.conflict.reason),
        trained=None if origin is None else TrainedSpan(
            from_ms=origin.train_from_ms, to_ms=origin.train_to_ms, run_id=origin.run_id
        ),
        evidence=scorer_evidence(evidence, bound.version),
        factor_set_version=bound.factors.factor_set_version,
    )  # fmt: skip


def _factor_row(
    spec: FactorSpec, value: FactorValue, scored: Contribution | None, evidence: Evidence | None
) -> FactorRow:
    """因子表的一行；`scored` 为 None 表示这个因子只观察不计分。"""
    return FactorRow(
        id=spec.id, family=spec.family, label=spec.label,
        layer="watch" if scored is None else scored.layer,
        history_class=spec.history_class, parity=spec.parity, raw=value.raw,
        raw_unit=spec.raw_unit, norm=value.norm, cat=value.cat, coverage=value.coverage,
        reason=value.reason, as_of_ms=value.as_of_ms,
        weight=0 if scored is None else scored.weight,
        sign=spec.prior_sign if scored is None else 1 if scored.sign > 0 else -1,
        points=None if scored is None else scored.points,
        baseline_n=value.baseline_n, seed_share=value.seed_share,
        evidence=factor_evidence(evidence, spec.id),
        # 计分方向由回测定时可以与预设方向不同，没有预设方向的也可能计分，所以两个都下发
        prior_sign=spec.prior_sign,
    )  # fmt: skip


def factor_rows(
    row: PanelRow,
    specs: Mapping[str, FactorSpec],
    live: ScoreResult,
    evidence: Evidence | None,
) -> tuple[FactorRow, ...]:
    """因子表：`row` 的全部因子，权重与得分取线上那一版的。"""
    scored = {item.factor_id: item for item in live.contributions}
    return tuple(
        _factor_row(specs[value.factor_id], value, scored.get(value.factor_id), evidence)
        for value in row.values
    )


def history_points(rows: Sequence[ScoreRecord]) -> tuple[ScorePoint, ...]:
    """评分记录 → 曲线上的点；分数为 null 的格不下发，曲线在那里断开。"""
    return tuple(
        ScorePoint(ts_ms=row.ts_ms, score=row.score, band=row.band)
        for row in rows
        if row.score is not None and row.band is not None
    )


def replayed_points(
    rows: Sequence[ScoreRecord], recorded: Collection[int]
) -> tuple[ScorePoint, ...]:
    """事后补算的点，只留最近的 `MAX_SCORE_REPLAYED` 个。

    Args:
        recorded: 线上当时有记录的格，含分数为 null 的。那些格以当时的为准：当时算不出，事后补上一个
            分数，看着就像当时给过。
    """
    return history_points([r for r in rows if r.ts_ms not in recorded])[-MAX_SCORE_REPLAYED:]


def score_range(history: Sequence[ScorePoint]) -> ScoreRange | None:
    """曲线上分数的分布；一个点都没有返回 None。"""
    scores = [point.score for point in history]
    if not scores:
        return None
    # 只有一个点时分位就是它自己；quantiles 在 3.12 上要求至少两个点
    cuts = quantiles(scores * 2 if len(scores) == 1 else scores, n=_DECILES, method="inclusive")
    return ScoreRange(min=min(scores), max=max(scores), p10=round(cuts[0], _RANGE_DIGITS),
                      p90=round(cuts[-1], _RANGE_DIGITS))  # fmt: skip


def _sample(scorer: LoadedScorer) -> tuple[DisclosureSample | None, DisclosureIc | None]:
    origin = scorer.rules.provenance
    if origin is None:
        return None, None
    span_days = (origin.train_to_ms - origin.train_from_ms) // DAY_MS
    sample = DisclosureSample(span_days=span_days, n_bars=origin.n_bars, n_eff=origin.n_eff)
    held = origin.holdout
    if held.ic is None or held.t_adj is None or held.n_eff is None:
        return sample, None
    return sample, DisclosureIc(
        window_h=scorer.rules.target_h, value=held.ic, t_adj=held.t_adj, n_eff=held.n_eff
    )


def disclosure(
    live: BoundScorer, evidence: Evidence | None, *, since_ms: int, now_ms: int, has_shadow: bool
) -> Disclosure:
    """口径与局限。"""
    rules = live.scorer.rules
    origin = rules.provenance
    sample, ic = _sample(live.scorer)
    notes = disclosure_notes(live.scorer, live.factors, has_shadow=has_shadow)
    return Disclosure(
        sample=sample, ic=ic,
        hypotheses_tested=None if origin is None else origin.hypotheses_tested,
        holdout_checked=origin is not None and origin.holdout.checked,
        live_since_ms=since_ms, live_days=max(0, now_ms - since_ms) // DAY_MS,
        notes=honest_notes(notes, len(rules.notes.base),
                           scorer_evidence(evidence, live.version), rules.target_h),
    )  # fmt: skip
