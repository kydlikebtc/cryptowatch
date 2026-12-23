"""P3 样例：cex_positions 块（CEX 估算层：大户倾向 + 估算批次）。"""

from __future__ import annotations

from typing import Final

from contract.cex_positions import (
    TILT_DERIVED_VENUES,
    TILT_ROWS,
    BatchItem,
    CexPositionsBlock,
    CexTilt,
    TiltConsensus,
    TiltDerived,
    TiltRow,
    VenueBatches,
    VenueLots,
)
from contract.chain_base import CEX_VENUES, CexVenue, PositionSide, UnavailableItem
from contract.hl_positions import CostBand
from contract.samples import chain_data as cd
from contract.samples import terminal_data as td
from contract.samples.data import GENERATED_MS
from contract.samples.hl_sample import build_hl_positions_block, usd_m

_PCT: Final = 100.0
_HOUR_MIN: Final = 60
_RESONANCE_TOP_N: Final = 5
_RESONANCE_OVERLAP: Final = 0.5
CEX_UNAVAILABLE: Final = UnavailableItem(
    id="cex_account_level",
    title="CEX 逐户持仓",
    reason="交易所公开接口只给比例与全市场总量，没有逐户数据",
)


def _tilt() -> CexTilt:
    shares = {key: seed[0] for key, seed in zip(TILT_ROWS, cd.TILT_SEEDS, strict=True)}
    zs = {key: seed[4] for key, seed in zip(TILT_ROWS, cd.TILT_SEEDS, strict=True)}
    derived: list[TiltDerived] = []
    for venue in TILT_DERIVED_VENUES:
        position = shares[(venue, "top_position")]
        account = shares[(venue, "top_account")]
        everyone = shares[(venue, "all_account")]
        derived.append(
            TiltDerived(
                venue=venue,
                size_ratio=round((position / (1 - position)) / (account / (1 - account)), 4),
                divergence_pp=round((account - everyone) * _PCT, 2),
                net_long_index=round(2 * position - 1, 4),
            )
        )
    return CexTilt(
        rows=tuple(
            TiltRow(
                venue=venue,
                kind=kind,
                long_share_pct=round(share * _PCT, 2),
                d1h=d1h,
                d24h=d24h,
                pctl=pctl,
                z=z,
                as_of_ms=cd.ago_min_ms(5),
            )
            for (venue, kind), (share, d1h, d24h, pctl, z) in zip(
                TILT_ROWS, cd.TILT_SEEDS, strict=True
            )
        ),
        derived=tuple(derived),
        consensus=TiltConsensus(
            label="aligned_long",
            z_binance=zs[("binance", "top_position")],
            z_okx=zs[("okx", "top_position")],
            z_min=cd.TILT_Z_MIN,
        ),
        notes=cd.TILT_NOTES,
    )


def _head_bands(side: PositionSide) -> list[CostBand]:
    bands = build_hl_positions_block().cost_bands or ()
    weight = {b.lo: b.long_usd_m if side == "long" else b.short_usd_m for b in bands}
    return sorted(bands, key=lambda b: -weight[b.lo])[:_RESONANCE_TOP_N]


def _resonance(seed: cd.BatchSeed) -> bool | None:
    if seed.side == "unknown":
        return None
    lo, _, hi = seed.cost
    overlap = sum(max(0.0, min(hi, b.hi) - max(lo, b.lo)) for b in _head_bands(seed.side))
    return overlap >= _RESONANCE_OVERLAP * (hi - lo)


def _cross_venue(seed: cd.BatchSeed) -> bool:
    return seed.side != "unknown" and any(
        other.venue != seed.venue and other.side == seed.side and other.ago_h == seed.ago_h
        for other in cd.BATCH_SEEDS
    )


def _batch(seed: cd.BatchSeed) -> BatchItem:
    first_ms = cd.ago_min_ms(seed.ago_h * _HOUR_MIN)
    lo, mid, hi = seed.cost
    direction = {"long": 1, "short": -1, "unknown": 0}[seed.side]
    return BatchItem(
        id=f"{seed.venue}:{seed.side}:{first_ms}",
        side=seed.side,
        first_ms=first_ms,
        hours=seed.hours,
        size_btc=seed.size_btc,
        size_usd_m=usd_m(seed.size_btc, mid),
        cost_lo=lo,
        cost_mid=mid,
        cost_hi=hi,
        range_lo=seed.high_low[0],
        range_hi=seed.high_low[1],
        confidence=seed.confidence,
        retained_pct=seed.retained_pct,
        retained_method="lots",
        pnl_pct=round(direction * (td.PRICE - mid) / mid * _PCT, 2) if direction else None,
        status=seed.status,
        status_label=cd.BATCH_STATUS_LABELS[seed.status],
        status_since_ms=cd.ago_min_ms(seed.since_h * _HOUR_MIN),
        cleared_reason=seed.reason,
        cross_venue=_cross_venue(seed),
        hl_resonance=_resonance(seed),
    )


def _venue_batches(venue: CexVenue) -> VenueBatches:
    baseline = cd.BASELINES[venue]
    if baseline is None:
        return VenueBatches(
            venue=venue, state="warming", baseline_btc=None, valid_hours=cd.OKX_VALID_HOURS,
            items=(), lots=None,
        )  # fmt: skip
    seeds = sorted((s for s in cd.BATCH_SEEDS if s.venue == venue), key=lambda s: -s.size_btc)
    long_btc, short_btc, long_pct, short_pct = cd.LOTS[venue]
    return VenueBatches(
        venue=venue,
        state="ok",
        baseline_btc=baseline[0],
        valid_hours=baseline[1],
        items=tuple(_batch(seed) for seed in seeds),
        lots=VenueLots(
            long_btc=long_btc,
            short_btc=short_btc,
            long_in_profit_pct=long_pct,
            short_in_profit_pct=short_pct,
            window_h=cd.LOT_WINDOW_H,
        ),
    )


def build_cex_positions_block() -> CexPositionsBlock:
    """样例 cex_positions 块 payload：币安 4 批、Bybit 2 批、OKX 积累中；两所同向偏多。"""
    return CexPositionsBlock(
        symbol=td.SYMBOL,
        price=td.PRICE,
        as_of_ms=GENERATED_MS,
        rule_version=cd.CEX_VERSION,
        tilt=_tilt(),
        batches=tuple(_venue_batches(venue) for venue in CEX_VENUES),
        unavailable=(CEX_UNAVAILABLE,),
    )
