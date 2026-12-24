"""P3 样例：hl_positions 块（Hyperliquid 逐户持仓层，实测口径）。全部派生量由种子分组算出。"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from typing import Final

from contract.chain_base import PositionSide, addr_id, addr_short, hl_event_id
from contract.core import DataHealth
from contract.hl_positions import (
    QUADRANT_IDS,
    CostBand,
    CostBandState,
    GroupFlow,
    HlCoverage,
    HlLiqEvent,
    HlPositionsBlock,
    LiqMagnet,
    LiqMap,
    LiqMapBin,
    PnlQuadrant,
    QuadrantId,
    RecentMove,
    RecentPnl,
    SmartEvent,
    TagGroup,
)
from contract.samples import chain_data as cd
from contract.samples import terminal_data as td
from contract.samples.chain_path import bar_at, typical
from contract.samples.data import GENERATED_MS

_M: Final = 1e6
_PCT: Final = 100.0
_HOT, _STALE, _UNIVERSE = cd.HL_COUNTS
Groups = Sequence[cd.HlGroupSeed]

_HEALTH: Final = (
    ("hyperliquid.info", 2_100, 412), ("hyperliquid.ws", 800, None),
    ("hyperliquid.leaderboard", 1_260_000, 5_230), ("market.db", 3_400, 6),
    ("binance.futures_data", 214_000, 188), ("bybit.v5", 209_000, 236), ("okx.v5", 211_000, 254),
)  # fmt: skip


def usd_m(btc: float, price: float = cd.HL_MARK) -> float:
    """币数量 × 价格，百万美元，保留 3 位小数。"""
    return round(btc * price / _M, 3)


def floor_to(value: float, step: float) -> float:
    """向下取整到 `step` 的倍数。"""
    return math.floor(value / step) * step


def _btc(groups: Iterable[cd.HlGroupSeed]) -> float:
    return sum(g.btc for g in groups)


def _upnl(group: cd.HlGroupSeed) -> float:
    direction = 1 if group.side == "long" else -1
    return direction * group.btc * (cd.HL_MARK - group.entry)


def _coverage() -> HlCoverage:
    tracked = _btc(cd.HL_GROUP_SEEDS)
    no_liq = _btc(g for g in cd.HL_GROUP_SEEDS if g.liq is None)
    return HlCoverage(
        pct=round(tracked / cd.HL_OI_BTC * _PCT, 2),
        tracked_usd_m=usd_m(tracked),
        oi_usd_m=usd_m(cd.HL_OI_BTC),
        oi_basis="two_sided",
        tracked_n=sum(g.n for g in cd.HL_GROUP_SEEDS),
        hot_n=_HOT,
        stale_n=_STALE,
        universe_n=_UNIVERSE,
        liq_px_missing_pct=round(no_liq / tracked * _PCT, 2),
        state="ok",
    )


def liq_level(lo: float, side: PositionSide) -> float:
    """清算档的价位：档中点；现价在档内且越过中点时，取现价到该侧档边的中点。"""
    hi, mid, mark = lo + cd.LIQ_BIN_USD, lo + cd.LIQ_BIN_USD / 2, cd.HL_MARK
    if side == "short" and mid <= mark < hi:
        return (mark + hi) / 2
    if side == "long" and lo < mark <= mid:
        return (lo + mark) / 2
    return mid


def _liq_bins() -> tuple[LiqMapBin, ...]:
    lo = cd.HL_MARK * (1 - cd.LIQ_RANGE_PCT / _PCT)
    hi = cd.HL_MARK * (1 + cd.LIQ_RANGE_PCT / _PCT)
    by_bin: dict[float, list[cd.HlGroupSeed]] = {}
    for group in cd.HL_GROUP_SEEDS:
        if group.liq is not None and lo <= group.liq <= hi:
            by_bin.setdefault(floor_to(group.liq, cd.LIQ_BIN_USD), []).append(group)
    return tuple(
        LiqMapBin(
            px=px,
            long_usd_m=usd_m(_btc(g for g in groups if g.side == "long")),
            short_usd_m=usd_m(_btc(g for g in groups if g.side == "short")),
            n=sum(g.n for g in groups),
        )
        for px, groups in sorted(by_bin.items())
    )


def _magnet(bins: tuple[LiqMapBin, ...]) -> LiqMagnet:
    up_limit = cd.HL_MARK * (1 + cd.MAGNET_RANGE_PCT / _PCT)
    dn_limit = cd.HL_MARK * (1 - cd.MAGNET_RANGE_PCT / _PCT)
    ups = [b for b in bins if b.short_usd_m and b.px <= up_limit]
    dns = [b for b in bins if b.long_usd_m and b.px >= dn_limit]
    up_w = sum(b.short_usd_m for b in ups)
    dn_w = sum(b.long_usd_m for b in dns)
    bias = (up_w - dn_w) / (up_w + dn_w)
    return LiqMagnet(
        bias=round(bias, 4),
        up_w_m=round(up_w, 3),
        dn_w_m=round(dn_w, 3),
        up_px=liq_level(max(ups, key=lambda b: b.short_usd_m).px, "short"),
        dn_px=liq_level(max(dns, key=lambda b: b.long_usd_m).px, "long"),
        label="up" if bias >= cd.MAGNET_THRESHOLD else "balanced",
        range_pct=cd.MAGNET_RANGE_PCT,
    )


def _quadrant_of(group: cd.HlGroupSeed) -> QuadrantId:
    if group.side == "long":
        return "long_underwater" if group.entry > cd.HL_MARK else "long_profit"
    return "short_underwater" if group.entry < cd.HL_MARK else "short_profit"


def _quadrants() -> tuple[PnlQuadrant, ...]:
    total = _btc(cd.HL_GROUP_SEEDS)
    rows: list[PnlQuadrant] = []
    for quadrant_id in QUADRANT_IDS:
        groups = [g for g in cd.HL_GROUP_SEEDS if _quadrant_of(g) == quadrant_id]
        bands: dict[float, float] = {}
        for g in groups:
            band = floor_to(g.entry, cd.BAND_USD)
            bands[band] = bands.get(band, 0.0) + g.btc
        rows.append(
            PnlQuadrant(
                id=quadrant_id,
                n=sum(g.n for g in groups),
                ntl_usd_m=usd_m(_btc(groups)),
                upnl_usd_m=round(sum(_upnl(g) for g in groups) / _M, 3),
                share_pct=round(_btc(groups) / total * _PCT, 2),
                top_band_lo=max(bands, key=lambda lo: bands[lo]),
            )
        )
    return tuple(rows)


def _band_state(lo: float, long_btc: float, short_btc: float) -> CostBandState:
    if lo <= cd.HL_MARK < lo + cd.BAND_USD:
        return "at_price"
    if abs(long_btc - short_btc) < cd.MIXED_RATIO * max(long_btc, short_btc):
        return "mixed"
    if long_btc > short_btc:
        return "long_profit_below" if lo < cd.HL_MARK else "long_trapped_above"
    return "short_trapped_below" if lo < cd.HL_MARK else "short_profit_above"


def _cost_bands() -> tuple[CostBand, ...]:
    limit = cd.HL_MARK * cd.BAND_RANGE_PCT / _PCT
    by_band: dict[float, list[cd.HlGroupSeed]] = {}
    for group in cd.HL_GROUP_SEEDS:
        lo = floor_to(group.entry, cd.BAND_USD)
        if abs(lo + cd.BAND_USD / 2 - cd.HL_MARK) <= limit:
            by_band.setdefault(lo, []).append(group)
    add_btc, sub_btc = cd.AT_PRICE_FLOW_BTC
    rows: list[CostBand] = []
    for lo, groups in sorted(by_band.items(), reverse=True):
        long_btc = _btc(g for g in groups if g.side == "long")
        short_btc = _btc(g for g in groups if g.side == "short")
        state = _band_state(lo, long_btc, short_btc)
        rows.append(
            CostBand(
                lo=lo,
                hi=lo + cd.BAND_USD,
                long_usd_m=usd_m(long_btc),
                short_usd_m=usd_m(short_btc),
                n=sum(g.n for g in groups),
                state_code=state,
                state_label=cd.BAND_LABELS[state],
                cohort_remain_pct=cd.COHORT_REMAIN.get(int(lo)),
                add_1h_usd_m=usd_m(add_btc) if state == "at_price" else None,
                sub_1h_usd_m=usd_m(sub_btc) if state == "at_price" else None,
            )
        )
    return tuple(rows)


def _smart_event(seed: cd.MoveSeed) -> SmartEvent:
    address = cd.sample_address(seed.address)
    price = typical(bar_at(seed.ago_min))
    return SmartEvent(
        id=hl_event_id(address, seed.tid),
        ts_ms=cd.event_ms(seed.ago_min),
        addr_id=addr_id(address),
        addr_short=addr_short(address),
        tag=seed.tag,
        is_whale=seed.is_whale,
        action=seed.action,
        side=seed.side,
        delta_btc=seed.delta_btc,
        delta_usd_m=usd_m(seed.delta_btc, price),
        pos_btc=seed.pos_btc,
        pos_usd_m=usd_m(seed.pos_btc, price),
        price=price,
        leverage=seed.leverage,
        entry_px=seed.entry_px,
        liq_px=seed.liq_px,
        confirmed=seed.confirmed,
        recent=tuple(
            RecentMove(ts_ms=cd.event_ms(ago), action=action, side=side, delta_btc=delta)
            for ago, action, side, delta in seed.recent
        ),
        d7=None
        if seed.d7 is None
        else RecentPnl(pnl_usd=seed.d7[0], rounds_n=seed.d7[1], win_rate_pct=seed.d7[2]),
    )


def build_smart_events() -> tuple[SmartEvent, ...]:
    """样例动向事件，按 ts_ms 降序、同刻按 id 升序。"""
    rows = (_smart_event(seed) for seed in cd.MOVE_SEEDS)
    return tuple(sorted(rows, key=lambda e: (-e.ts_ms, e.id)))


def build_hl_liq_events() -> tuple[HlLiqEvent, ...]:
    """样例大户强平（均已确认），排序同上。"""
    rows: list[HlLiqEvent] = []
    for index, ago_min, side, size, method, closed_pnl, prev_value in cd.LIQ_SEEDS:
        address = cd.sample_address(index)
        price = typical(bar_at(ago_min))
        ts_ms = cd.event_ms(ago_min)
        rows.append(
            HlLiqEvent(
                id=hl_event_id(address, ts_ms),
                ts_ms=ts_ms,
                addr_id=addr_id(address),
                addr_short=addr_short(address),
                side=side,
                size_btc=size,
                price=price,
                ntl_usd_m=usd_m(size, price),
                method=method,
                closed_pnl_usd=closed_pnl,
                prev_account_value_usd=prev_value,
                damage_pct=round(abs(closed_pnl) / prev_value * _PCT, 2),
            )
        )
    return tuple(sorted(rows, key=lambda e: (-e.ts_ms, e.id)))


def _flow(seed: tuple[float, float, int]) -> GroupFlow:
    traded, enrolled, traded_n = seed
    return GroupFlow(traded_net_btc=traded, enrolled_net_btc=enrolled, traded_n=traded_n)


def _tag_group(seed: cd.TagSeed) -> TagGroup:
    long_n, short_n = seed.n
    long_btc, short_btc = seed.btc
    long_px, short_px = seed.avg_px
    long_win, short_win = seed.win_n
    return TagGroup(
        tag=seed.tag,
        n=long_n + short_n,
        long_usd_m=usd_m(long_btc),
        short_usd_m=usd_m(short_btc),
        long_n=long_n,
        short_n=short_n,
        long_avg_px=long_px,
        short_avg_px=short_px,
        long_upnl_usd_m=usd_m(long_btc, cd.HL_MARK - long_px),
        short_upnl_usd_m=usd_m(short_btc, short_px - cd.HL_MARK),
        long_win_pct=round(long_win / long_n * _PCT, 2),
        short_win_pct=round(short_win / short_n * _PCT, 2),
        flow_1h=_flow(seed.flow_1h),
        flow_24h=_flow(seed.flow_24h),
    )


def build_hl_positions_block() -> HlPositionsBlock:
    """样例 hl_positions 块 payload：覆盖率约 79%、磁力偏上方、7 条动向、3 条强平。"""
    bins = _liq_bins()
    total_usd = _btc(cd.HL_GROUP_SEEDS) * cd.HL_MARK
    return HlPositionsBlock(
        symbol=td.SYMBOL,
        price=cd.HL_MARK,
        as_of_ms=GENERATED_MS,
        rule_version=cd.HL_CALC_VERSION,
        profile_rule_version=cd.PROFILE_VERSION,
        coverage=_coverage(),
        liq_map=LiqMap(
            bin_usd=cd.LIQ_BIN_USD,
            min_pos_usd=cd.LIQ_MIN_POS_USD,
            range_pct=cd.LIQ_RANGE_PCT,
            bins=bins,
            magnet=_magnet(bins),
        ),
        quadrants=_quadrants(),
        net_upnl_pct=round(sum(_upnl(g) for g in cd.HL_GROUP_SEEDS) / total_usd * _PCT, 4),
        cost_bands=_cost_bands(),
        tags=tuple(_tag_group(seed) for seed in cd.TAG_SEEDS),
        smart_events=build_smart_events(),
        liq_events=build_hl_liq_events(),
        attributions=(),
        data_health=tuple(
            DataHealth(
                source=source,
                ok=True,
                last_ok_ms=GENERATED_MS - age_ms,
                latency_ms=latency_ms,
                error=None,
            )
            for source, age_ms, latency_ms in _HEALTH
        ),
    )
