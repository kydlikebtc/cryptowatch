"""链上哨兵测试共用的小工厂：各块与快照。

所有工厂都返回经过契约校验的不可变对象；默认值是一组自洽、**不触发任何规则**的读数，
测试只改自己关心的字段。地址一律是合成的截断形式。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from chain.domain import BigTradeCell
from chain.sentinel import BigTradeWindow, ChainSnapshot
from chain.testing import NOW_MS, synthetic_address
from contract import (
    CEX_VENUES,
    HL_GROUPS,
    QUADRANT_IDS,
    TILT_ROWS,
    BatchItem,
    CexPositionsBlock,
    CexTilt,
    CexVenue,
    CostBand,
    CoverageState,
    HlCoverage,
    HlLiqEvent,
    HlPositionsBlock,
    LeverageWeight,
    LiqBand,
    LiqCalibration,
    LiqEstBlock,
    LiqMagnet,
    LiqMap,
    LiqMapBin,
    LiqProfile,
    PnlQuadrant,
    RecentPnl,
    SmartEvent,
    SweptBand,
    TagGroup,
    TiltConsensus,
    TiltDerived,
    TiltLabel,
    TiltRow,
    VenueBatches,
    VenueMmr,
    addr_id,
    addr_short,
    hl_event_id,
)

MIN: Final = 60_000
H: Final = 60 * MIN
NOW: Final = NOW_MS + 8 * H + 2 * MIN
"""默认的「本轮」：08:02 UTC，刚过一根 1H 的收盘。"""
HOUR_CLOSE: Final = NOW_MS + 8 * H
PRICE: Final = 97_100.0
SIDE_SIGN: Final = {"long": 1, "short": -1, "unknown": 0}


# ---------------------------------------------------------------- Hyperliquid
def smart_event(index: int = 1, **overrides: Any) -> SmartEvent:
    """第 index 个地址的一次动作；默认是已确认的常盈利地址开多，变动 $5M。"""
    address = synthetic_address(index)
    base: dict[str, Any] = {
        "id": hl_event_id(address, 1_000 + index),
        "ts_ms": NOW - 30_000,
        "addr_id": addr_id(address),
        "addr_short": addr_short(address),
        "tag": "smart",
        "is_whale": False,
        "action": "open",
        "side": "long",
        "delta_btc": 51.5,
        "delta_usd_m": 5.0,
        "pos_btc": 51.5,
        "pos_usd_m": 5.0,
        "price": 97_050.0,
        "leverage": 20.0,
        "entry_px": 97_050.0,
        "liq_px": 92_400.0,
        "confirmed": True,
        "recent": (),
        "d7": RecentPnl(pnl_usd=350_000.0, rounds_n=12, win_rate_pct=66.7),
    }
    return SmartEvent(**{**base, **overrides})


def liq_event(index: int = 1, **overrides: Any) -> HlLiqEvent:
    """第 index 个地址的一次已确认强平；默认多头 $3.1M。"""
    address = synthetic_address(100 + index)
    ts_ms = overrides.get("ts_ms", NOW - 3 * MIN)
    base: dict[str, Any] = {
        "id": hl_event_id(address, ts_ms),
        "ts_ms": ts_ms,
        "addr_id": addr_id(address),
        "addr_short": addr_short(address),
        "side": "long",
        "size_btc": 32.0,
        "price": 96_800.0,
        "ntl_usd_m": 3.1,
        "method": "market",
        "closed_pnl_usd": -640_000.0,
        "prev_account_value_usd": 1_000_000.0,
        "damage_pct": 64.0,
    }
    return HlLiqEvent(**{**base, **overrides})


def magnet(label: str = "up", bias: float = 0.4, **overrides: Any) -> LiqMagnet:
    base: dict[str, Any] = {
        "bias": bias, "up_w_m": 140.0, "dn_w_m": 60.0, "up_px": 99_000.0, "dn_px": 94_500.0,
        "label": label, "range_pct": 10.0,
    }  # fmt: skip
    return LiqMagnet(**{**base, **overrides})


def wall(px: float, *, long_m: float = 0.0, short_m: float = 0.0, n: int = 12) -> LiqMapBin:
    return LiqMapBin(px=px, long_usd_m=long_m, short_usd_m=short_m, n=n)


def liq_map(bins: Sequence[LiqMapBin] = (), mag: LiqMagnet | None = None) -> LiqMap:
    ordered = tuple(sorted(bins, key=lambda b: b.px))
    return LiqMap(bin_usd=250.0, min_pos_usd=50_000.0, range_pct=20.0, bins=ordered, magnet=mag)


def hl_block(
    *,
    price: float | None = PRICE,
    pct: float | None = 82.0,
    bins: Sequence[LiqMapBin] = (),
    mag: LiqMagnet | None = None,
    smart: Sequence[SmartEvent] = (),
    liqs: Sequence[HlLiqEvent] = (),
    now_ms: int = NOW,
) -> HlPositionsBlock:
    """HL 块；覆盖率低于 30（或没有）时按契约把各地图置空。"""
    state: CoverageState = "census" if pct is None or pct < 30 else "warming" if pct < 70 else "ok"
    census = state == "census"
    quadrants = tuple(
        PnlQuadrant(id=q, n=1, ntl_usd_m=10.0, upnl_usd_m=0.1, share_pct=25.0, top_band_lo=96_000.0)
        for q in QUADRANT_IDS
    )
    coverage = HlCoverage(
        pct=pct, tracked_usd_m=3_000.0, oi_usd_m=3_700.0, oi_basis="two_sided", tracked_n=900,
        hot_n=300, stale_n=4, universe_n=9_000, liq_px_missing_pct=4.0, state=state,
    )  # fmt: skip
    bands: tuple[CostBand, ...] = ()
    return HlPositionsBlock(
        symbol="BTC",
        price=price,
        as_of_ms=now_ms,
        rule_version="hl-calc-test",
        profile_rule_version="profiles-test",
        coverage=coverage,
        liq_map=None if census else liq_map(bins, mag),
        quadrants=None if census else quadrants,
        net_upnl_pct=None if census else 0.4,
        cost_bands=None if census else bands,
        tags=tuple(TagGroup(tag=t, n=0, long_usd_m=0.0, short_usd_m=0.0) for t in HL_GROUPS),
        smart_events=tuple(sorted(smart, key=lambda e: (-e.ts_ms, e.id))),
        liq_events=tuple(sorted(liqs, key=lambda e: (-e.ts_ms, e.id))),
        attributions=(),
        data_health=(),
    )


# ---------------------------------------------------------------- CEX 估算层
def batch(
    venue: CexVenue = "binance",
    side: str = "long",
    first_ms: int = HOUR_CLOSE - H,
    **overrides: Any,
) -> BatchItem:
    """一个估算批次；默认是刚收盘那根 1H 的多头新批次。"""
    base: dict[str, Any] = {
        "id": f"{venue}:{side}:{first_ms}",
        "side": side,
        "first_ms": first_ms,
        "hours": 1,
        "size_btc": 1_234.0,
        "size_usd_m": 120.1,
        "cost_lo": 96_900.0,
        "cost_mid": 97_150.0,
        "cost_hi": 97_400.0,
        "range_lo": 96_500.0,
        "range_hi": 97_900.0,
        "confidence": "high",
        "retained_pct": 100.0,
        "retained_method": "lots",
        "pnl_pct": None if side == "unknown" else -0.05,
        "status": "unlabeled" if side == "unknown" else "fresh",
        "status_label": "方向不明" if side == "unknown" else "新批次",
        "status_since_ms": first_ms + H,
        "cleared_reason": None,
        "cross_venue": False,
        "hl_resonance": None,
    }
    return BatchItem(**{**base, **overrides})


def consensus(label: TiltLabel | None = "neutral", z_b: float = 0.3, z_o: float = 0.2) -> Any:
    if label is None:
        return TiltConsensus(label=None, z_binance=z_b, z_okx=None, z_min=1.0)
    return TiltConsensus(label=label, z_binance=z_b, z_okx=z_o, z_min=1.0)


def cex_block(
    items: Sequence[BatchItem] = (),
    *,
    tilt: TiltConsensus | None = None,
    states: dict[str, str] | None = None,
    price: float | None = PRICE,
    as_of_ms: int = NOW,
) -> CexPositionsBlock:
    """CEX 块；`states` 可把某所改成 warming / disabled（其 items 自动清空）。"""
    wanted = states or {}
    batches = tuple(
        VenueBatches.model_validate({
            "venue": venue,
            "state": wanted.get(venue, "ok"),
            "baseline_btc": 950.0 if wanted.get(venue, "ok") == "ok" else None,
            "valid_hours": 700,
            "items": tuple(sorted(
                (i for i in items
                 if i.id.startswith(f"{venue}:") and wanted.get(venue, "ok") == "ok"),
                key=lambda i: -i.size_btc,
            )),
            "lots": None,
        })
        for venue in CEX_VENUES
    )  # fmt: skip
    rows = tuple(
        TiltRow(
            venue=venue, kind=kind, long_share_pct=56.2, d1h=0.4, d24h=-1.1, pctl=71.0, z=0.3,
            as_of_ms=as_of_ms,
        )
        for venue, kind in TILT_ROWS
    )  # fmt: skip
    derived = tuple(
        TiltDerived(venue=venue, size_ratio=1.1, divergence_pp=2.0, net_long_index=0.1)
        for venue in ("binance", "okx")
    )
    return CexPositionsBlock(
        symbol="BTC",
        price=price,
        as_of_ms=as_of_ms,
        rule_version="cex-test",
        tilt=CexTilt(rows=rows, derived=derived, consensus=tilt or consensus(), notes=("口径",)),
        batches=batches,
        unavailable=(),
    )


# ---------------------------------------------------------------- 清算估算带
def band(px_lo: float, side: str = "long", strength: str = "high", rel: float = 82.0) -> LiqBand:
    """一条 $150 宽的估算带（未校准，没有金额）。"""
    return LiqBand.model_validate({
        "px_lo": px_lo, "px_hi": px_lo + 150, "side": side, "rel": rel, "strength": strength,
        "amount_m": None, "resonance": False,
    })  # fmt: skip


def swept(px: float, side: str = "long", profile: str = "major", **overrides: Any) -> SweptBand:
    base: dict[str, Any] = {
        "ts_ms": NOW - 2 * MIN, "px": px, "side": side, "profile": profile, "rel": 82.0,
        "model_usd_m": None, "actual_usd_m": 3.4, "actual_lower_bound": True,
    }  # fmt: skip
    return SweptBand(**{**base, **overrides})


def liq_est_block(
    *,
    short: Sequence[LiqBand] = (),
    major: Sequence[LiqBand] = (),
    swept_rows: Sequence[SweptBand] = (),
    status: str = "uncalibrated",
    price: float | None = PRICE,
    as_of_ms: int = NOW,
) -> LiqEstBlock:
    profiles = tuple(
        LiqProfile.model_validate({
            "id": pid,
            "window_h": 72.0 if pid == "short" else 720.0,
            "half_life_h": 72.0 if pid == "short" else 336.0,
            "leverage": (LeverageWeight(lev=25, w=1.0),),
            "mmr": (VenueMmr(venue="binance", mmr=0.004),),
            "bands": tuple(sorted(bands, key=lambda b: -b.px_lo)),
            "bins": (),
        })
        for pid, bands in (("short", short), ("major", major))
    )  # fmt: skip
    return LiqEstBlock(
        symbol="BTC",
        price=price,
        as_of_ms=as_of_ms,
        rule_version="liq-est-test",
        venues_used=CEX_VENUES,
        model_share_pct=60.0,
        calibration=LiqCalibration.model_validate(
            {"status": status, "as_of_ms": None, "lift": None, "spearman": None, "days": None}
        ),
        profiles=profiles,
        swept=tuple(sorted(swept_rows, key=lambda s: -s.ts_ms)),
        unavailable=(),
        disclaimer="模型估算",
    )


# ---------------------------------------------------------------- 大额成交与快照
def cell(
    venue: CexVenue = "binance",
    *,
    buy: float = 0.0,
    sell: float = 0.0,
    open_ms: int = HOUR_CLOSE - 5 * MIN,
    price_bin: float = 97_050.0,
    tier: Any = 3,
    n: int = 1,
) -> BigTradeCell:
    return BigTradeCell(venue, "BTC", open_ms, price_bin, tier, buy, sell, n)


def small_trades(start_ms: int, end_ms: int) -> tuple[BigTradeCell, ...]:
    """每分钟一笔最低档的小单：成交流一直连着的样子。"""
    return tuple(cell(buy=1.1, tier=1, open_ms=ms) for ms in range(start_ms, end_ms, MIN))


def taker_window(*cells: BigTradeCell, end_ms: int = HOUR_CLOSE) -> BigTradeWindow:
    """刚收完的 15 分钟窗口，每分钟都有成交；默认是 07:45–08:00 UTC。"""
    start_ms = end_ms - 15 * MIN
    return BigTradeWindow(start_ms, end_ms, (*small_trades(start_ms, end_ms), *cells))


def snap(now_ms: int = NOW, **overrides: Any) -> ChainSnapshot:
    """一轮快照；默认三个块都在、健康、没有任何可报的事。"""
    base: dict[str, Any] = {
        "now_ms": now_ms,
        "hl": hl_block(now_ms=now_ms),
        "cex": cex_block(as_of_ms=now_ms),
        "liq_est": liq_est_block(as_of_ms=now_ms),
        "big_trades_window": taker_window(),
        "health": (),
        "magnet_label_rounds": 0,
        "coverage_low_since_ms": None,
        "leaderboard_last_ok_ms": now_ms - 10 * MIN,
        "marketdb_bad_since_ms": None,
        "hl_429_10m": 0,
    }
    return ChainSnapshot(**{**base, **overrides})


def bare(now_ms: int = NOW) -> ChainSnapshot:
    """什么数据都没有的一轮。"""
    return snap(now_ms, hl=None, cex=None, liq_est=None, leaderboard_last_ok_ms=None)
