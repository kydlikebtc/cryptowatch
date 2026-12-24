"""终端页样例：P1 的 structure / market / macro 块，以及 P1 六个块 + P2 三个块的样例信封。"""

from __future__ import annotations

from typing import Any, Final

from pydantic import BaseModel

from contract.core import DataHealth
from contract.derivatives import DerivativesBlock
from contract.envelope import BLOCK_SPECS, BlockEnvelope, build_envelope
from contract.ladder import LadderBlock
from contract.macro import MacroBlock, MacroItem
from contract.market import MarketBlock, MaxpainPull, OptionsKpi
from contract.options import OptionsBlock
from contract.pivots import PivotsBlock
from contract.price import PriceTick
from contract.range import RangeBlock
from contract.samples import terminal_data as td
from contract.samples.data import GENERATED_MS
from contract.samples.derivatives_sample import build_derivatives_block
from contract.samples.ladder_sample import build_ladder_from
from contract.samples.options_sample import build_options_block, date_ms
from contract.samples.sentinels_sample import build_sentinels_block
from contract.samples.structure_sample import build_pivots_block, build_range_block
from contract.sentinels import SentinelsBlock
from contract.structure import NakedPoc, StructureBlock, VaRel, VpLevels, VpPair, VpSet

_PCT: Final = 100.0
_MACRO_LAG_MS: Final = 40 * 60_000

TERMINAL_BLOCKS: Final = ("market", "derivatives", "structure", "options", "ladder", "macro")
"""P1 新增的六个块，按规格 3.1–3.6 的顺序。"""
P2_BLOCKS: Final = ("range", "pivots", "sentinels")
"""P2 新增的三个块。"""


def _va_rel(val: float, vah: float) -> VaRel:
    if vah < td.PRICE:
        return "above"
    return "below" if val > td.PRICE else "inside"


def _vp_levels(bin_usd: float, seed: tuple[float, float, float, float]) -> VpLevels:
    val, poc, vah, volume = seed
    return VpLevels(
        val=val, poc=poc, vah=vah, bin_usd=bin_usd, volume_btc=volume, va_rel=_va_rel(val, vah)
    )


def _vp_pair(period: str) -> VpPair:
    bin_usd, cur, prev = td.VP[period]
    return VpPair(cur=_vp_levels(bin_usd, cur), prev=_vp_levels(bin_usd, prev))


def build_structure_block() -> StructureBlock:
    """样例 structure 块 payload：月 / 周 / 日各两组三线、5 个裸 POC。"""
    return StructureBlock(
        vp=VpSet(month=_vp_pair("month"), week=_vp_pair("week"), day=_vp_pair("day")),
        naked_pocs=tuple(
            NakedPoc.model_validate(
                {
                    "period": period,
                    "period_start_ms": date_ms(start),
                    "price": price,
                    "age_periods": age,
                }
            )
            for period, start, price, age in td.NAKED_POCS
        ),
        venues_used=td.VENUES_USED,
    )


def _maxpain_pull(options: OptionsBlock) -> MaxpainPull | None:
    near = [e for e in options.expiries if e.rem_h <= td.MAXPAIN_WINDOW_H and e.max_pain]
    if not near:
        return None
    target = max(near, key=lambda e: e.oi_btc)
    if target.max_pain is None:  # pragma: no cover - 上面已过滤
        return None
    dist_atr = (target.max_pain - td.PRICE) / td.ATR_4H
    decay_w = min(1.0, max(0.0, 1 - target.rem_h / td.MAXPAIN_WINDOW_H))
    return MaxpainPull(
        pull=round(dist_atr * decay_w * target.oi_share, 4),
        mp_px=target.max_pain,
        rem_h=target.rem_h,
        expiry=target.expiry,
        oi_share=target.oi_share,
        dist_atr=round(dist_atr, 4),
        decay_w=round(decay_w, 4),
    )


def build_market_block() -> MarketBlock:
    """样例 market 块 payload；期权 KPI 与痛点磁吸取自样例 options 块。"""
    options = build_options_block()
    premium = td.SPOT_COINBASE - td.SPOT_BINANCE
    return MarketBlock(
        symbol=td.SYMBOL,
        price=td.PRICE,
        change_24h_pct=td.CHANGE_24H_PCT,
        atr_1h=td.ATR_1H,
        atr_4h=td.ATR_4H,
        ma55_daily=td.MA55_DAILY,
        ma55_dist_pct=round((td.PRICE / td.MA55_DAILY - 1) * _PCT, 2),
        ma55_bias="long_only" if td.PRICE >= td.MA55_DAILY else "short_only",
        cb_premium_usd=round(premium, 2),
        cb_premium_pct=round(premium / td.SPOT_BINANCE * _PCT, 4),
        options_kpi=OptionsKpi(
            dvol=options.dvol,
            skew_25d_7d=options.skew_25d_7d,
            pc_ratio_oi=options.pc_ratio_oi,
            gex_m=options.gex_total_m,
            gamma_flip=options.gamma_flip,
        ),
        maxpain_pull=_maxpain_pull(options),
        data_health=tuple(
            DataHealth(
                source=source,
                ok=ok,
                last_ok_ms=GENERATED_MS - age_ms,
                latency_ms=latency_ms,
                error=error,
            )
            for source, ok, age_ms, latency_ms, error in td.DATA_HEALTH
        ),
    )


def build_ladder_block() -> LadderBlock:
    """样例 ladder 块 payload（ladder-1.2）：由 structure / options / derivatives / range / pivots
    五个样例块汇成；背离与套单条目和 sentinels 样例里的对应事件同源。"""
    return build_ladder_from(
        build_structure_block(),
        build_options_block(),
        build_derivatives_block(),
        build_range_block(),
        build_pivots_block(),
    )


def build_macro_block() -> MacroBlock:
    """样例 macro 块 payload：稳定币市值可用，其余条目「未接入」。"""
    stablecoin = MacroItem(
        id="stablecoin_cap",
        title="稳定币总市值",
        available=True,
        reason=None,
        value=td.STABLECOIN_CAP_BN,
        unit="usd_bn",
        change_7d_pct=td.STABLECOIN_CHANGE_7D_PCT,
        as_of_ms=GENERATED_MS - _MACRO_LAG_MS,
        source="DefiLlama",
    )
    missing = tuple(
        MacroItem(
            id=item_id,
            title=title,
            available=False,
            reason=td.MACRO_UNAVAILABLE_REASON,
            value=None,
            unit=None,
            change_7d_pct=None,
            as_of_ms=None,
            source=None,
        )
        for item_id, title in td.MACRO_UNAVAILABLE
    )
    return MacroBlock(items=(stablecoin, *missing))


def build_price_tick() -> PriceTick:
    """样例实时价：与样例 market 块同一时刻、同一价格。"""
    return PriceTick(symbol=td.SYMBOL, price=td.PRICE, ts_ms=GENERATED_MS)


def _envelope[PayloadT: BaseModel](block: str, payload: PayloadT) -> BlockEnvelope[PayloadT]:
    cadence_s = BLOCK_SPECS[block].default_cadence_s
    return build_envelope(block, payload, generated_ms=GENERATED_MS, cadence_s=cadence_s)


def build_market_envelope() -> BlockEnvelope[MarketBlock]:
    """样例 market 信封。"""
    return _envelope("market", build_market_block())


def build_derivatives_envelope() -> BlockEnvelope[DerivativesBlock]:
    """样例 derivatives 信封。"""
    return _envelope("derivatives", build_derivatives_block())


def build_structure_envelope() -> BlockEnvelope[StructureBlock]:
    """样例 structure 信封。"""
    return _envelope("structure", build_structure_block())


def build_options_envelope() -> BlockEnvelope[OptionsBlock]:
    """样例 options 信封。"""
    return _envelope("options", build_options_block())


def build_ladder_envelope() -> BlockEnvelope[LadderBlock]:
    """样例 ladder 信封。"""
    return _envelope("ladder", build_ladder_block())


def build_macro_envelope() -> BlockEnvelope[MacroBlock]:
    """样例 macro 信封。"""
    return _envelope("macro", build_macro_block())


def build_range_envelope() -> BlockEnvelope[RangeBlock]:
    """样例 range 信封。"""
    return _envelope("range", build_range_block())


def build_pivots_envelope() -> BlockEnvelope[PivotsBlock]:
    """样例 pivots 信封。"""
    return _envelope("pivots", build_pivots_block())


def build_sentinels_envelope() -> BlockEnvelope[SentinelsBlock]:
    """样例 sentinels 信封。"""
    return _envelope("sentinels", build_sentinels_block())


def build_p2_envelopes() -> tuple[BlockEnvelope[Any], ...]:
    """三个 P2 样例信封，顺序同 `P2_BLOCKS`。"""
    return (build_range_envelope(), build_pivots_envelope(), build_sentinels_envelope())


def build_terminal_envelopes() -> tuple[BlockEnvelope[Any], ...]:
    """六个 P1 样例信封，顺序同 `TERMINAL_BLOCKS`。"""
    return (
        build_market_envelope(),
        build_derivatives_envelope(),
        build_structure_envelope(),
        build_options_envelope(),
        build_ladder_envelope(),
        build_macro_envelope(),
    )
