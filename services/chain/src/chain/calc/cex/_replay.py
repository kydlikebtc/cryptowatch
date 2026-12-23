"""`cex-replay` 的统计（规格第 14 节）：把一段历史逐小时喂给状态机，汇总批次的行为。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Final

from chain.calc.cex._ledger import baseline_threshold
from chain.calc.cex._status import HOUR_MS, opening_side
from chain.calc.cex.batches import initial_batch_state, step_batches
from chain.calc.cex.types import Batch, BatchState, CexHour, VenueReplay
from chain.calc.mathx import percentile
from chain.rules import CexRules
from contract import BATCH_STATUSES, BatchSide

__all__ = ["replay_stats"]

_RETENTION_AGES_H: Final = (6, 24, 72)
_PCT: Final = 100.0
_MEDIAN: Final = 50.0

_BatchKey = tuple[int, BatchSide]
_Trail = Mapping[int, float]
"""一个批次的留存轨迹：年龄（小时）→ 留存比例。"""


def replay_stats(hours: Sequence[CexHour], rules: CexRules) -> VenueReplay:
    """从空状态回放；`hours` 非空、升序。"""
    state = initial_batch_state(hours[0].venue, rules)
    trails: dict[_BatchKey, dict[int, float]] = {}
    cleared: dict[_BatchKey, float] = {}
    concurrent: list[float] = []
    status_hours: Counter[str] = Counter()
    unknown = increases = 0
    for hour in hours:
        state = step_batches(state, (hour,), rules)
        for batch in state.batches:
            status_hours[batch.status] += 1
            _record(batch, state.cursor_ms, trails, cleared)
        if len(state.deltas) >= rules.baseline.min_hours:
            concurrent.append(_born_recently(trails, state, rules))
        if hour.d_oi is not None and hour.d_oi > 0:
            increases += 1
            unknown += opening_side(hour, state.atr, rules) == "unknown"
    baseline = baseline_threshold(state.deltas, rules)
    last_oi = state.deltas[-1].oi_end if state.deltas else 0.0
    return VenueReplay(
        venue=state.venue,
        start_ms=hours[0].open_ms,
        end_ms=hours[-1].open_ms + HOUR_MS,
        hours_n=len(hours),
        valid_hours_n=sum(1 for hour in hours if hour.d_oi is not None),
        baseline_base=baseline,
        baseline_oi_pct=None if baseline is None or last_oi <= 0 else baseline / last_oi * _PCT,
        batches_n=len(trails),
        concurrent_median=percentile(concurrent, _MEDIAN),
        unknown_hours_pct=unknown / increases * _PCT if increases else None,
        retention=tuple((age, _retention_at(age, trails, cleared)) for age in _RETENTION_AGES_H),
        status_hours=tuple((status, status_hours[status]) for status in BATCH_STATUSES),
    )


def _record(
    batch: Batch,
    close_ms: int,
    trails: dict[_BatchKey, dict[int, float]],
    cleared: dict[_BatchKey, float],
) -> None:
    """记下这一小时的留存；出清的另存终值，更大的年龄沿用它（避免只统计活下来的批次）。"""
    key: _BatchKey = (batch.first_ms, batch.side)
    retained = batch.remaining_base / batch.size_base
    if batch.status == "cleared":
        cleared.setdefault(key, retained)
    if batch.status != "expired":
        trails.setdefault(key, {})[(close_ms - batch.first_ms) // HOUR_MS] = retained


def _born_recently(trails: Mapping[_BatchKey, _Trail], state: BatchState, rules: CexRules) -> float:
    since_ms = state.cursor_ms - rules.status.expire_h * HOUR_MS
    return float(sum(1 for first_ms, _ in trails if first_ms >= since_ms))


def _retention_at(
    age_h: int, trails: Mapping[_BatchKey, _Trail], cleared: Mapping[_BatchKey, float]
) -> float | None:
    """到这个年龄时的留存中位数（%）；还没活到该年龄又没出清的批次不计。"""
    values = [
        trail[age_h] if age_h in trail else cleared[key]
        for key, trail in trails.items()
        if age_h in trail or (key in cleared and age_h > max(trail))
    ]
    median = percentile(values, _MEDIAN)
    return None if median is None else median * _PCT
