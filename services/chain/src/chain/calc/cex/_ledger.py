"""批次状态机的账本部分：ATR 与基线、lot 的登记与冲减、显著小时并入批次（规格 6.2）。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import replace

from chain.calc.cex._status import (
    HOUR_MS,
    TERMINAL,
    confidence,
    opening_side,
    position_of,
    zone_for,
)
from chain.calc.cex.types import (
    Batch,
    BatchState,
    CexHour,
    CostZone,
    HourDelta,
    Lot,
    Reduction,
    Signal,
)
from chain.calc.mathx import clamp, percentile
from chain.rules import CexRules
from common.logging import get_logger
from contract import PositionSide

__all__ = [
    "advance_atr",
    "baseline_threshold",
    "in_window",
    "reduce_side",
    "refresh_net_oi",
    "register",
]

_log = get_logger(__name__)
_PCT = 100.0


def advance_atr(
    state: BatchState, hour: CexHour, period: int
) -> tuple[float | None, tuple[float, ...]]:
    """推进一根 1H 的 Wilder ATR，返回 `(atr, 起步期的真实波幅)`；算法同 `mathx.wilder_atr`。"""
    if state.last_close is None:
        return state.atr, state.atr_seed
    true_range = max(
        hour.high - hour.low, abs(hour.high - state.last_close), abs(hour.low - state.last_close)
    )
    if state.atr is not None:
        return (state.atr * (period - 1) + true_range) / period, ()
    seed = (*state.atr_seed, true_range)
    return (math.fsum(seed) / period, ()) if len(seed) >= period else (None, seed)


def in_window(
    deltas: tuple[HourDelta, ...], before_ms: int, window_ms: int
) -> tuple[HourDelta, ...]:
    """`[before_ms − window_ms, before_ms)` 内的有效小时。"""
    return tuple(d for d in deltas if before_ms - window_ms <= d.open_ms < before_ms)


def baseline_threshold(deltas: Sequence[HourDelta], rules: CexRules) -> float | None:
    """显著小时的门槛：`max(正向 ΔOI 的 P90, 最近一次期末 OI × 0.5%)`；有效小时不足为 None。"""
    if len(deltas) < rules.baseline.min_hours:
        return None
    high = percentile([d.d_oi for d in deltas if d.d_oi > 0], rules.baseline.percentile)
    floor = deltas[-1].oi_end * rules.baseline.min_oi_pct / _PCT
    threshold = max(high or 0.0, floor)
    return threshold if threshold > 0 else None


def refresh_net_oi(state: BatchState, hour: CexHour) -> BatchState:
    """方向不明的批次没有 lot 可冲减：留存退化为「末个显著小时之后的 OI 净变化」。"""
    if hour.oi_end is None:
        return state
    oi_end = hour.oi_end

    def refreshed(batch: Batch) -> Batch:
        if batch.side != "unknown" or batch.status in TERMINAL:
            return batch
        return replace(batch, remaining_base=_left_by_net_oi(batch, oi_end))

    return replace(state, batches=tuple(refreshed(batch) for batch in state.batches))


def _left_by_net_oi(batch: Batch, oi: float) -> float:
    """方向不明的批次在 OI 为 `oi` 时的剩余量：不会超过初始规模，也不为负。"""
    return clamp(batch.size_base + oi - batch.oi_at_end, 0.0, batch.size_base)


def reduce_side(
    state: BatchState, hour: CexHour, side: PositionSide | None, rules: CexRules
) -> BatchState:
    """减仓小时：把 |ΔOI| 按剩余量比例分摊给被平掉那一侧的全部在场 lot。

    同侧 lot 的缩减比例处处相同，所以批次的剩余量乘同一个比例即可，不必逐笔对应。

    - 有买卖量但方向不一致（`side` 为 None）：不冲减，宁可留着。
    - 缺买卖量：判不出平的是哪一侧，按剩余量分摊给两侧，受影响的批次改标 `net_oi`。
      一直不冲减的话，断流期间批次会永远显示 100% 留存。
    """
    if hour.d_oi is None or hour.d_oi >= 0 or (side is None and hour.cvd_base is not None):
        return state
    hit = ("long", "short") if side is None else (side,)
    total = math.fsum(lot.remaining_base for lot in state.lots if lot.side in hit)
    if total <= 0:
        return state
    keep = max(0.0, 1.0 - abs(hour.d_oi) / total)

    def reduced(batch: Batch) -> Batch:
        if batch.side not in hit or batch.status in TERMINAL:
            return batch
        amount = batch.remaining_base * (1.0 - keep)
        where = position_of(batch, hour.close, state.atr, rules)
        return replace(
            batch,
            remaining_base=batch.remaining_base * keep,
            retained_method="net_oi" if side is None else batch.retained_method,
            reductions=(*batch.reductions, Reduction(hour.open_ms, amount, where)),
        )

    return replace(
        state,
        lots=tuple(
            replace(lot, remaining_base=lot.remaining_base * keep) if lot.side in hit else lot
            for lot in state.lots
        ),
        batches=tuple(reduced(batch) for batch in state.batches),
    )


def register(
    state: BatchState, hour: CexHour, threshold: float | None, rules: CexRules
) -> BatchState:
    """增仓小时：可定向的记一笔 lot；达到门槛的并入或新建批次。"""
    size, oi_end = hour.d_oi, hour.oi_end
    if size is None or oi_end is None or size <= 0:
        return state
    side = opening_side(hour, state.atr, rules)
    zone = zone_for(hour, side)
    lots, signals = state.lots, state.signals
    significant = threshold is not None and size >= threshold
    if side != "unknown":
        lots = (*lots, Lot(hour.open_ms, side, size, size, zone.mid))
        signals = (*signals, Signal(hour.open_ms, side)) if significant else signals
    if not significant:
        return replace(state, lots=lots)
    fresh = Batch(
        side=side, first_ms=hour.open_ms, last_ms=hour.open_ms, hours=1, size_base=size,
        size_usd=size * hour.vwap, cost=zone, range_lo=hour.low, range_hi=hour.high,
        cvd_base=hour.cvd_base, vol_base=hour.vol_base,
        confidence=confidence(hour.cvd_base, hour.vol_base, rules), remaining_base=size,
        retained_method="net_oi" if side == "unknown" else "lots", oi_at_end=oi_end,
        reductions=(), status="unlabeled" if side == "unknown" else "fresh",
        status_since_ms=hour.open_ms + HOUR_MS,
    )  # fmt: skip
    target = _merge_target(state.batches, fresh, state.atr, rules)
    merged = fresh if target is None else _merged(target, fresh, rules)
    _log.info(
        "cex_batch_created" if target is None else "cex_batch_merged", venue=state.venue,
        side=side, first_ms=merged.first_ms, hour_ms=hour.open_ms, d_oi=size,
        threshold=threshold, cvd=hour.cvd_base, vol=hour.vol_base, close=hour.close,
        size=merged.size_base, hours=merged.hours, cost_lo=merged.cost.lo, cost_hi=merged.cost.hi,
        confidence=merged.confidence,
    )  # fmt: skip
    kept = tuple(batch for batch in state.batches if batch is not target)
    batches = tuple(sorted((*kept, merged), key=lambda b: (b.first_ms, b.side)))
    return replace(state, lots=lots, signals=signals, batches=batches)


def _merge_target(
    batches: Sequence[Batch], fresh: Batch, atr: float | None, rules: CexRules
) -> Batch | None:
    """可以并入的批次：未终结、同向、间隔不超过上限，且成本区重叠或中值足够近；取最近的一个。"""
    reach_ms = (rules.merge.max_gap_h + 1) * HOUR_MS
    near = (atr or 0.0) * rules.merge.mid_atr_ratio
    candidates = [
        batch
        for batch in batches
        if batch.status not in TERMINAL
        and batch.side == fresh.side
        and fresh.first_ms - batch.last_ms <= reach_ms
        and (_overlaps(batch.cost, fresh.cost) or abs(batch.cost.mid - fresh.cost.mid) <= near)
    ]
    return max(candidates, key=lambda b: b.last_ms, default=None)


def _overlaps(left: CostZone, right: CostZone) -> bool:
    return max(left.lo, right.lo) <= min(left.hi, right.hi)


def _merged(batch: Batch, fresh: Batch, rules: CexRules) -> Batch:
    """并入一个显著小时：规模与剩余量各自相加，成本区按规模加权；id 由首小时决定，不变。

    方向不明的批次按 OI 净变化算剩余量：并入时把基准一起挪动，之前流失的部分才不会被勾销。
    """
    size = batch.size_base + fresh.size_base

    def blend(old: float, new: float) -> float:
        return (old * batch.size_base + new * fresh.size_base) / size

    has_cvd = batch.cvd_base is not None and fresh.cvd_base is not None
    cvd = (batch.cvd_base or 0.0) + (fresh.cvd_base or 0.0) if has_cvd else None
    volume = batch.vol_base + fresh.vol_base
    unknown = batch.side == "unknown"
    before = _left_by_net_oi(batch, fresh.oi_at_end - fresh.size_base)
    remaining = (before if unknown else batch.remaining_base) + fresh.remaining_base
    return replace(
        batch,
        last_ms=fresh.last_ms,
        hours=batch.hours + 1,
        size_base=size,
        size_usd=batch.size_usd + fresh.size_usd,
        cost=CostZone(
            blend(batch.cost.lo, fresh.cost.lo),
            blend(batch.cost.mid, fresh.cost.mid),
            blend(batch.cost.hi, fresh.cost.hi),
        ),
        range_lo=min(batch.range_lo, fresh.range_lo),
        range_hi=max(batch.range_hi, fresh.range_hi),
        cvd_base=cvd,
        vol_base=volume,
        confidence=confidence(cvd, volume, rules),
        remaining_base=remaining,
        oi_at_end=fresh.oi_at_end + size - remaining if unknown else fresh.oi_at_end,
    )
