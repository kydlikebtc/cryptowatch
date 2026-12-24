"""样例 derivatives 块：费率、OI、现货净买卖、基差；合计与比率都由种子派生。"""

from __future__ import annotations

import math
from typing import Final

from contract.derivatives import (
    OI_VENUES,
    BasisAlert,
    BasisInfo,
    BasisPoint,
    BasisVenueRow,
    DerivativesBlock,
    FlowWindow,
    FundingRow,
    OiFlow,
    OiRow,
    SpotRow,
    Wall,
    Zone,
)
from contract.samples import terminal_data as td
from contract.samples.data import GENERATED_MS

_MIN_MS: Final = 60_000
_HOURS_8: Final = 8
_DAY_H: Final = 24
_MILLION: Final = 1_000_000
_PCT: Final = 100.0
_SERIES_POINTS: Final = _DAY_H * 60 // td.BASIS_SERIES_STEP_MIN + 1


def _funding_row(seed: td.FundingSeed) -> FundingRow:
    code, label, tone = seed.state
    return FundingRow(
        venue=seed.venue,
        rate_8h_pct=round(seed.rate_pct * _HOURS_8 / seed.interval_h, 4),
        interval_h=seed.interval_h,
        d1=seed.d1,
        d4=seed.d4,
        d24=seed.d24,
        oi_d4_pct=seed.oi_d4_pct,
        px_d4_pct=seed.px_d4_pct,
        state_code=code,
        state_label=label,
        tone=tone,
    )


def _oi_row(
    venue: str,
    oi_btc: float,
    d4_btc: float,
    d24_btc: float,
    flow: tuple[float, ...] | None,
    verdict: str | None,
    missing: tuple[str, ...] = (),
) -> OiRow:
    names = ("open_long", "close_long", "open_short", "close_short", "unknown")
    return OiRow.model_validate(
        {
            "venue": venue,
            "oi_btc": round(oi_btc, 1),
            "oi_usd_m": round(oi_btc * td.PRICE / _MILLION, 1),
            "d4_btc": round(d4_btc, 1),
            "d24_btc": round(d24_btc, 1),
            "d24_pct": round(d24_btc / (oi_btc - d24_btc) * _PCT, 2),
            "flow_24h": None if flow is None else OiFlow(**dict(zip(names, flow, strict=True))),
            "verdict": verdict,
            "missing_venues": missing,
        }
    )


def _oi_missing_row(venue: str) -> OiRow:
    """取不到数据的场所：行仍在，数值全为 null。"""
    empty = dict.fromkeys(name for name in OiRow.model_fields if name != "missing_venues")
    return OiRow.model_validate({**empty, "venue": venue})


def _oi_rows() -> tuple[OiRow, ...]:
    known: dict[str, OiRow] = {
        s.venue: _oi_row(s.venue, s.oi_btc, s.d4_btc, s.d24_btc, s.flow, s.verdict) for s in td.OI
    }
    by_venue = known | {venue: _oi_missing_row(venue) for venue in td.OI_MISSING}
    flows = [s.flow for s in td.OI if s.flow is not None]
    total_flow = tuple(round(sum(column), 1) for column in zip(*flows, strict=True))
    total = _oi_row(
        "total",
        sum(s.oi_btc for s in td.OI),
        sum(s.d4_btc for s in td.OI),
        sum(s.d24_btc for s in td.OI),
        total_flow,
        td.OI_TOTAL_VERDICT,
        td.OI_MISSING,
    )
    return (total, *(by_venue[venue] for venue in OI_VENUES if venue != "total"))


def _zones(seeds: tuple[tuple[float, float], ...]) -> tuple[Zone, ...]:
    return tuple(
        Zone(lo=lo, hi=lo + td.ZONE_BUCKET_USD, net_btc=net, side="buy" if net >= 0 else "sell")
        for lo, net in seeds
    )


def _spot_row(seed: td.SpotSeed) -> SpotRow:
    net = seed.buy_24h_btc - seed.sell_24h_btc
    walls = tuple(
        Wall(
            side=side,
            price=price,
            btc=btc,
            usd_m=round(btc * price / _MILLION, 2),
            persistence=persistence,
        )
        for side, price, btc, persistence in seed.walls
    )
    return SpotRow(
        venue=seed.venue,
        net_24h_btc=round(net, 1),
        buy_24h_btc=seed.buy_24h_btc,
        sell_24h_btc=seed.sell_24h_btc,
        base_7d_btc=seed.base_7d_btc,
        base_30d_btc=seed.base_30d_btc,
        rate_1h=seed.rate_1h,
        rate_4h=seed.rate_4h,
        rate_24h=round(net / _DAY_H, 2),
        zones_24h=_zones(seed.zones_24h),
        zones_72h=_zones(seed.zones_72h),
        walls=walls,
        wall_covered_pct=seed.wall_covered_pct,
    )


def _basis_pct(mark: float, spot: float) -> float:
    return round((mark / spot - 1) * _PCT, 4)


def _basis_series(current: float) -> tuple[BasisPoint, ...]:
    """近 24h、每 5 分钟一点的确定性波形；最后一点就是当前值。"""
    last = _SERIES_POINTS - 1
    points = []
    for i in range(_SERIES_POINTS):
        wave = 0.008 * math.sin((i - last) / 23) + 0.004 * math.sin((i - last) / 7)
        drift = -0.006 * (last - i) / last
        ts_ms = GENERATED_MS - (last - i) * td.BASIS_SERIES_STEP_MIN * _MIN_MS
        points.append(BasisPoint(ts_ms=ts_ms, val_pct=round(current + wave + drift, 4)))
    return tuple(points)


def _alert(val_pct: float, z30: float) -> BasisAlert:
    for level, (val_min, z_min) in (
        ("super", td.BASIS_ALERT_SUPER),
        ("regular", td.BASIS_ALERT_REGULAR),
    ):
        if abs(val_pct) >= val_min and abs(z30) >= z_min:
            return level  # type: ignore[return-value]
    return "none"


def _basis() -> BasisInfo:
    venues = tuple(
        BasisVenueRow.model_validate({"venue": venue, "val_pct": _basis_pct(mark, spot)})
        for venue, mark, spot in td.BASIS_VENUES
    )
    val = venues[0].val_pct
    if val is None:  # pragma: no cover - 种子数据保证主场所有值
        raise ValueError("样例主场所基差不能为空")
    series = _basis_series(val)
    values = [p.val_pct for p in series]
    per_hour = 60 // td.BASIS_SERIES_STEP_MIN
    z30 = round((val - td.BASIS_MEAN30_PCT) / td.BASIS_STD30_PCT, 2)
    return BasisInfo(
        val_pct=val,
        z30=z30,
        mean30_pct=td.BASIS_MEAN30_PCT,
        std30_pct=td.BASIS_STD30_PCT,
        d1=round(val - values[-1 - per_hour], 4),
        d4=round(val - values[-1 - 4 * per_hour], 4),
        d24=round(val - values[0], 4),
        min24_pct=min(values),
        max24_pct=max(values),
        alert=_alert(val, z30),
        venues=venues,
        series_24h=series,
    )


def _flow_windows() -> tuple[FlowWindow, ...]:
    return tuple(
        FlowWindow(
            hours=hours,
            end_ms=GENERATED_MS,
            spot_net_btc=spot_net,
            spot_vol_btc=spot_vol,
            perp_net_btc=perp_net,
            perp_vol_btc=perp_vol,
        )
        for hours, spot_net, spot_vol, perp_net, perp_vol in td.FLOW_WINDOWS
    )


def build_derivatives_block() -> DerivativesBlock:
    """样例 derivatives 块 payload：4 行费率、6 行 OI（一所缺数据）、2 行现货、基差、净流窗口。"""
    return DerivativesBlock(
        funding=tuple(_funding_row(seed) for seed in td.FUNDING),
        oi=_oi_rows(),
        spot=tuple(_spot_row(seed) for seed in td.SPOT),
        basis=_basis(),
        rule_version=td.RULE_VERSION,
        flow_windows=_flow_windows(),
    )
