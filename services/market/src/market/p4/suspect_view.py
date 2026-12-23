"""把样本账本与重估结果拼成 `pivots.suspected`（规格 9.3 / 12.4）。

- 整块只讲一个方向：这根 4H 条创新高就讲见顶、创新低就讲见底，两个基准率也取这个方向的，
  精度、区间、提升倍数与基准率因此可比。一根条同时创新高和新低时取触发模型多的一侧，再比总分。
- 门槛不成立（没创新高 / 新低）时没有当前得分，历史统计按两个方向合并给出，条件取值留空。
- 收盘那一刻拐点就已确认的行不是「提前看出来的」，精度、基准率与行数一律不含（`counted_rows`）。
- 样本不足 30 次的精度、区间、提升倍数，以及分母不足 30 的基准率，一律给 null。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Final

from contract import SAMPLE_MIN_N, Suspected, sample_tag_of
from contract.pivots import (
    MAX_ACTIVE_COMBOS,
    ComboHit,
    SuspectCombos,
    SuspectFeature,
    SuspectModel,
)
from market.p4.suspect_book import Book
from market.p4.suspect_state import KINDS, SuspectState
from market.p4.suspect_weekly import WEEK_MS, combo_rules_at
from quant.pivots.combos import ComboStat, active_hits, combos_of
from quant.pivots.conditions import ConditionId
from quant.pivots.models import ModelRule, ModelScore, Precision, precision_of, score_model
from quant.pivots.truth import PivotKind, PivotRow
from quant.series import OFFICIAL_STEP_MS, bucket_open
from quant.stats.wilson import wilson_interval

__all__ = ["build_view", "unavailable"]

_PCT: Final = 100.0
_PCT_DIGITS: Final = 2
_VALUE_DIGITS: Final = 4
_LABEL_SEP: Final = " + "


@dataclass(frozen=True, slots=True)
class _Focus:
    """这一块讲哪个方向；`row` 是当前这根条在该方向上的样本行，门槛不成立为 None。"""

    row: PivotRow | None
    kinds: tuple[PivotKind, ...]


@dataclass(frozen=True, slots=True)
class _Rates:
    """两个基准率，0–1；分母不足时为 None。"""

    all_bars: float | None
    rows: float | None


def unavailable(reason: str) -> Suspected:
    """还给不出结论：只有原因。"""
    return Suspected(available=False, reason=reason)


def _score(state: SuspectState, model: ModelRule, row: PivotRow) -> ModelScore:
    return score_model(model, row.conditions, state.pick(row.kind, model).threshold)


def _focus(book: Book, state: SuspectState) -> _Focus:
    current = [r for r in book.rows if r.bar_ms + OFFICIAL_STEP_MS == book.as_of_ms]
    if not current:
        return _Focus(None, KINDS)

    def strength(row: PivotRow) -> tuple[int, int]:
        scores = [_score(state, model, row) for model in book.rules.models]
        return sum(s.fired for s in scores), sum(s.score for s in scores)

    row = max(current, key=strength)
    return _Focus(row, (row.kind,))


def _ratio(hits: float, n: int) -> float | None:
    """占比；分母不足 `SAMPLE_MIN_N` 时宁可不给。"""
    return hits / n if n >= SAMPLE_MIN_N else None


def _rates(book: Book, kinds: Sequence[PivotKind]) -> _Rates:
    """两个方向合并时：样本行按行数合并，全部 4H 条按方向各数一遍（分母是条数 × 2）。"""
    found = [book.rates(kind, book.as_of_ms) for kind in kinds]
    return _Rates(
        all_bars=_ratio(sum((r.all_bars or 0) * r.n_bars for r in found),
                        sum(r.n_bars for r in found)),
        rows=_ratio(sum((r.rows or 0) * r.n_rows for r in found), sum(r.n_rows for r in found)),
    )  # fmt: skip


def _pooled(parts: Sequence[Precision], base_rate: float | None, *, in_sample: bool) -> Precision:
    n, hits = sum(p.n for p in parts), sum(p.hits for p in parts)
    interval = wilson_interval(hits, n)
    precision = hits / n if n else None
    low, high = (None, None) if interval is None else interval
    lift = precision / base_rate if precision is not None and base_rate else None
    return Precision(n, hits, precision, low, high, lift, in_sample)


def _history(
    book: Book, state: SuspectState, model: ModelRule, focus: _Focus, base_rate: float | None
) -> Precision:
    """滚动窗口里的历史精度：样本外的触发够 `oos_min_n` 次就只用样本外的，否则全用并标样本内。

    两个方向合并时按合计判断够不够；单一方向时就是 `precision_of` 的结果。
    """
    start_ms = book.as_of_ms - book.window_ms
    rows = [r for r in book.rows if r.decided_ms is not None and r.decided_ms > start_ms]

    def counted(kind: PivotKind, *, everything: bool) -> Precision:
        # 把「选定时刻」挪到截止时刻，样本外就是空的，`precision_of` 给出全部已决行；
        # 反过来只要样本外的，是把「至少几行」放到 1。
        pick = state.pick(kind, model).as_quant()
        rules = book.rules if everything else book.rules.model_copy(update={"oos_min_n": 1})
        shifted = replace(pick, fixed_ms=book.as_of_ms) if everything else pick
        return precision_of(model, shifted, rows, kind, base_rate, book.as_of_ms, rules)

    outside = [p for k in focus.kinds if not (p := counted(k, everything=False)).in_sample]
    if sum(p.n for p in outside) >= book.rules.oos_min_n:
        return _pooled(outside, base_rate, in_sample=False)
    everything = [counted(k, everything=True) for k in focus.kinds]
    return _pooled(everything, base_rate, in_sample=True)


def _pct(share: float | None) -> float | None:
    return None if share is None else round(share * _PCT, _PCT_DIGITS)


def _features(
    model: ModelRule, row: PivotRow | None, labels: Mapping[str, str]
) -> tuple[SuspectFeature, ...]:
    values = {} if row is None else {c.id: c for c in row.conditions}

    def one(cid: ConditionId) -> SuspectFeature:
        found = values.get(cid)
        value = None if found is None or found.value is None else round(found.value, _VALUE_DIGITS)
        return SuspectFeature(id=cid, label=labels[cid], hit=None if found is None else found.hit,
                              value=value)  # fmt: skip

    return tuple(one(cid) for cid in model.points)


def _model(
    book: Book,
    state: SuspectState,
    model: ModelRule,
    focus: _Focus,
    base_rate: float | None,
    labels: Mapping[str, str],
) -> SuspectModel:
    row = focus.row
    score = None if row is None else _score(state, model, row)
    past = _history(book, state, model, focus, base_rate)
    enough = past.n >= SAMPLE_MIN_N
    # 没有当前方向时两侧阈值可能不同，显示较严的那个
    threshold = max(state.pick(kind, model).threshold for kind in focus.kinds)
    return SuspectModel(
        id=model.id,
        label=model.label,
        kind=None if row is None else row.kind,
        score=0 if score is None else score.score,
        threshold=threshold,
        fired=score is not None and score.fired,
        features=_features(model, row, labels),
        precision_pct=_pct(past.precision) if enough else None,
        n=past.n,
        ci_low_pct=_pct(past.ci_low) if enough else None,
        ci_high_pct=_pct(past.ci_high) if enough else None,
        lift=round(past.lift, _PCT_DIGITS) if enough and past.lift is not None else None,
        sample_tag=sample_tag_of(past.n),
        in_sample=past.in_sample,
    )


def _combos(
    book: Book, state: SuspectState, stats: Sequence[ComboStat], labels: Mapping[str, str]
) -> SuspectCombos:
    current = [r for r in book.rows if r.bar_ms + OFFICIAL_STEP_MS == book.as_of_ms]
    hits = [
        stat
        for row in current
        for stat in active_hits(
            row.conditions, [s for s in stats if s.kind == row.kind], MAX_ACTIVE_COMBOS
        )
    ]
    top = sorted(hits, key=lambda s: (-(s.lb or 0.0), s.combo_id))[:MAX_ACTIVE_COMBOS]
    # 收盘时拐点就已确认的行不进统计，这里的行数也不含它们，两边对得上。
    window = [
        r
        for r in book.rows
        if r.bar_ms >= book.as_of_ms - book.window_ms and not r.confirmed_on_close
    ]
    week_ms = state.week_ms
    total = len(stats) or len(KINDS) * len(combos_of(*combo_rules_at(book, book.as_of_ms)))
    return SuspectCombos(
        active=sum(1 for s in stats if s.active),
        total=total,
        rows_total=len(window),
        rows_done=sum(1 for r in window if r.is_pivot is not None),
        reestimated_ms=week_ms,
        next_ms=bucket_open(book.as_of_ms, "1w") + WEEK_MS,
        active_hits=tuple(
            ComboHit(combo_id=s.combo_id, kind=s.kind,
                     label=_LABEL_SEP.join(labels[cid] for cid in s.combo_id.split("+")))
            for s in top
        ),
    )  # fmt: skip


def build_view(book: Book, state: SuspectState, stats: Sequence[ComboStat]) -> Suspected:
    """当前这根 4H 条的四个模型得分、历史精度与组合库摘要。

    Args:
        stats: 最近一次重估（`state.week_ms`）的全部组合；从未重估为空。
    """
    labels: dict[str, str] = {rule.id: rule.label for rule in book.rules.conditions}
    focus = _focus(book, state)
    rates = _rates(book, focus.kinds)
    models = tuple(
        _model(book, state, model, focus, rates.rows, labels) for model in book.rules.models
    )
    fired = [model.kind for model in models if model.fired]
    return Suspected(
        available=True,
        reason=None,
        as_of_ms=book.as_of_ms,
        rule_version=state.rule_version,
        base_rate_all_pct=_pct(rates.all_bars),
        base_rate_rows_pct=_pct(rates.rows),
        fired_high=fired.count("high"),
        fired_low=fired.count("low"),
        models=models,
        combos=_combos(book, state, stats, labels),
    )
