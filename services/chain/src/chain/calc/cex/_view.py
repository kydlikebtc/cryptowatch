"""把批次状态翻译成对外的 `VenueBatches`（规格 6.2 第 7、8 步与 9.2）。"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Final

from chain.calc.cex._ledger import baseline_threshold
from chain.calc.cex.types import Batch, BatchState, CostZone, Lot
from chain.calc.mathx import clamp
from chain.rules import CexRules
from contract import BatchItem, CexVenue, CostBand, PositionSide, VenueBatches, VenueLots

__all__ = ["batches_view", "lots_view"]

_PCT: Final = 100.0
_USD_PER_M: Final = 1e6
_PRICE_DP: Final = 2
_PCT_DP: Final = 2
_QTY_DP: Final = 4


def batches_view(
    state: BatchState,
    price: float | None,
    *,
    hl_cost_bands: Sequence[CostBand] | None,
    peers: Mapping[CexVenue, BatchState],
    rules: CexRules,
) -> VenueBatches:
    """见 `chain.calc.cex.batches.venue_batches`。"""
    valid_hours = len(state.deltas)
    if valid_hours < rules.baseline.min_hours:
        return VenueBatches(
            venue=state.venue, state="warming", baseline_btc=None, valid_hours=valid_hours,
            items=(), lots=None,
        )  # fmt: skip
    threshold = baseline_threshold(state.deltas, rules)
    shown = sorted(
        (batch for batch in state.batches if batch.status != "expired"),
        key=lambda b: (-b.size_base, -b.first_ms),
    )[: rules.display.max_items]
    return VenueBatches(
        venue=state.venue,
        state="ok",
        baseline_btc=None if threshold is None else round(threshold, _QTY_DP),
        valid_hours=valid_hours,
        items=tuple(
            _item(
                batch, state, price,
                cross_venue=_cross_venue(batch, state, peers),
                resonance=_resonance(batch, hl_cost_bands, rules),
                rules=rules,
            )
            for batch in shown
        ),
        lots=lots_view(state.lots, price, rules),
    )  # fmt: skip


def lots_view(lots: Sequence[Lot], price: float | None, rules: CexRules) -> VenueLots:
    """全部在场 lot 的汇总；`*_in_profit_pct` 按数量计，没有该侧 lot 或没有现价时为 null。"""
    long_btc, long_pct = _side_summary(lots, "long", price)
    short_btc, short_pct = _side_summary(lots, "short", price)
    return VenueLots(
        long_btc=long_btc, short_btc=short_btc, long_in_profit_pct=long_pct,
        short_in_profit_pct=short_pct, window_h=float(rules.lots.window_h),
    )  # fmt: skip


def _side_summary(
    lots: Sequence[Lot], side: PositionSide, price: float | None
) -> tuple[float, float | None]:
    held = [lot for lot in lots if lot.side == side]
    total = math.fsum(lot.remaining_base for lot in held)
    if price is None or total <= 0:
        return round(total, _QTY_DP), None
    winning = math.fsum(
        lot.remaining_base
        for lot in held
        if (lot.cost_mid < price if side == "long" else lot.cost_mid > price)
    )
    return round(total, _QTY_DP), round(clamp(winning / total * _PCT, 0.0, _PCT), _PCT_DP)


def _item(
    batch: Batch,
    state: BatchState,
    price: float | None,
    *,
    cross_venue: bool,
    resonance: bool | None,
    rules: CexRules,
) -> BatchItem:
    retained = clamp(batch.remaining_base / batch.size_base * _PCT, 0.0, _PCT)
    return BatchItem(
        id=f"{state.venue}:{batch.side}:{batch.first_ms}",
        side=batch.side,
        first_ms=batch.first_ms,
        hours=batch.hours,
        size_btc=round(batch.size_base, _QTY_DP),
        size_usd_m=round(batch.size_usd / _USD_PER_M, _QTY_DP),
        cost_lo=round(batch.cost.lo, _PRICE_DP),
        cost_mid=round(batch.cost.mid, _PRICE_DP),
        cost_hi=round(batch.cost.hi, _PRICE_DP),
        range_lo=round(batch.range_lo, _PRICE_DP),
        range_hi=round(batch.range_hi, _PRICE_DP),
        confidence=batch.confidence,
        retained_pct=round(retained, _PCT_DP),
        retained_method=batch.retained_method,
        pnl_pct=_pnl_pct(batch, price),
        status=batch.status,
        status_label=rules.display.status_labels[batch.status],
        status_since_ms=batch.status_since_ms,
        cleared_reason=batch.cleared_reason,
        cross_venue=cross_venue,
        hl_resonance=resonance,
    )


def _pnl_pct(batch: Batch, price: float | None) -> float | None:
    """方向 × (现价 − 成本中值) ÷ 成本中值；方向不明或没有现价为 None。"""
    if price is None or batch.side == "unknown":
        return None
    direction = 1.0 if batch.side == "long" else -1.0
    return round(direction * (price - batch.cost.mid) / batch.cost.mid * _PCT, _PCT_DP)


def _cross_venue(batch: Batch, state: BatchState, peers: Mapping[CexVenue, BatchState]) -> bool:
    """这个批次的某个显著小时里，另有场所出现同向的显著增仓。"""
    if batch.side == "unknown":
        return False
    own = {
        signal.open_ms
        for signal in state.signals
        if signal.side == batch.side and batch.first_ms <= signal.open_ms <= batch.last_ms
    }
    return any(
        signal.side == batch.side and signal.open_ms in own
        for venue, peer in peers.items()
        if venue != state.venue
        for signal in peer.signals
    )


def _resonance(batch: Batch, bands: Sequence[CostBand] | None, rules: CexRules) -> bool | None:
    """批次成本区被同方向的 HL 头部成本带盖住的比例是否达标；HL 不可用或方向不明为 None。"""
    if bands is None or batch.side == "unknown":
        return None
    is_long = batch.side == "long"
    weights = {band.lo: band.long_usd_m if is_long else band.short_usd_m for band in bands}
    heads = sorted(
        (band for band in bands if weights[band.lo] > 0), key=lambda b: (-weights[b.lo], b.lo)
    )[: rules.resonance.top_n]
    return _covered_pct(batch.cost, heads) >= rules.resonance.min_overlap_pct


def _covered_pct(zone: CostZone, bands: Sequence[CostBand]) -> float:
    """成本区被各带覆盖的百分比；宽度为 0 时看它是否落在某条带里。"""
    width = zone.hi - zone.lo
    if width <= 0:
        return _PCT if any(band.lo <= zone.lo < band.hi for band in bands) else 0.0
    overlap = math.fsum(max(0.0, min(zone.hi, band.hi) - max(zone.lo, band.lo)) for band in bands)
    return overlap / width * _PCT
