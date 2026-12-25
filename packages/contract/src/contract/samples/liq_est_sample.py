"""P3 样例：liq_est 块（清算估算带，未校准：没有任何金额）。"""

from __future__ import annotations

import math
from typing import Final, cast

from contract.chain_base import CEX_VENUES, CexVenue, UnavailableItem
from contract.liq_est import (
    LIQ_PROFILES,
    BandStrength,
    CalibrationGap,
    CalibrationProgress,
    LeverageWeight,
    LiqBand,
    LiqCalibration,
    LiqEstBin,
    LiqEstBlock,
    LiqProfile,
    LiqProfileId,
    SweptBand,
    VenueMmr,
)
from contract.samples import chain_data as cd
from contract.samples import terminal_data as td
from contract.samples.chain_path import MINUTE_MS, path_bars
from contract.samples.data import GENERATED_MS

_BIN_USD: Final = 250.0
_VIEW_PCT: Final = 15.0
_MIN_REL: Final = 1.0
_SWEEP_WINDOW_MS: Final = 5 * MINUTE_MS
_MMR: Final[dict[CexVenue, float]] = {"binance": 0.004, "bybit": 0.0033, "okx": 0.004}
# 档 → (窗口小时, 半衰期小时, ((杠杆, 权重), …))
_PROFILES: Final[dict[LiqProfileId, tuple[float, float, tuple[tuple[float, float], ...]]]] = {
    "short": (72.0, 72.0, ((25.0, 0.30), (50.0, 0.35), (100.0, 0.35))),
    "major": (720.0, 336.0, ((5.0, 0.15), (10.0, 0.30), (25.0, 0.30), (50.0, 0.15), (100.0, 0.10))),
}
DEFI_UNAVAILABLE: Final = UnavailableItem(
    id="defi_liq", title="DeFi 清算位", reason="没有长期可用的免费数据源"
)


def _rel_at(profile: LiqProfileId, side: str, px: float) -> float:
    """该价位的相对强度：各峰的高斯形状叠加，按本图最大值归一到 0–100。"""
    peaks = [p for p in cd.LIQ_PEAKS if p[0] == profile and p[1] == side]
    total = sum(w * math.exp(-(((px - c) / half) ** 2)) for _, _, c, w, half, _ in peaks)
    return round(min(100.0, total * 100.0), 1)


def _bins(profile: LiqProfileId) -> tuple[LiqEstBin, ...]:
    lo = math.ceil(td.PRICE * (1 - _VIEW_PCT / 100) / _BIN_USD)
    hi = math.floor(td.PRICE * (1 + _VIEW_PCT / 100) / _BIN_USD)
    rows: list[LiqEstBin] = []
    for index in range(lo, hi + 1):
        px = index * _BIN_USD
        long_rel = _rel_at(profile, "long", px) if px < td.PRICE else 0.0
        short_rel = _rel_at(profile, "short", px) if px > td.PRICE else 0.0
        if max(long_rel, short_rel) >= _MIN_REL:
            rows.append(LiqEstBin(px=px, long_rel=long_rel, short_rel=short_rel))
    return tuple(rows)


def _bands(profile: LiqProfileId) -> tuple[LiqBand, ...]:
    rows = [
        LiqBand(
            px_lo=band[0],
            px_hi=band[1],
            side=side,
            rel=_rel_at(profile, side, center),
            strength=cast("BandStrength", band[2]),
            amount_m=None,
            resonance=center in cd.LIQ_RESONANCE,
        )
        for name, side, center, _, _, band in cd.LIQ_PEAKS
        if name == profile and band is not None
    ]
    return tuple(sorted(rows, key=lambda b: -b.px_lo))


def _profile(profile: LiqProfileId) -> LiqProfile:
    window_h, half_life_h, weights = _PROFILES[profile]
    return LiqProfile(
        id=profile,
        window_h=window_h,
        half_life_h=half_life_h,
        leverage=tuple(LeverageWeight(lev=lev, w=w) for lev, w in weights),
        mmr=tuple(VenueMmr(venue=venue, mmr=_MMR[venue]) for venue in CEX_VENUES),
        bands=_bands(profile),
        bins=_bins(profile),
    )


def _actual_usd_m(ts_ms: int, end_ms: int, side: str) -> float:
    """样例行情里从开始扫到扫完、前后各加 5 分钟的实际强平额（同侧）。"""
    return round(
        sum(
            bar.liq_long_m if side == "long" else bar.liq_short_m
            for bar in path_bars()
            if ts_ms - _SWEEP_WINDOW_MS <= bar.open_ms < end_ms + _SWEEP_WINDOW_MS
        ),
        2,
    )


def _swept_band(seed: cd.SweptSeed) -> SweptBand:
    ago_min, minutes, px, (px_lo, px_hi), side, profile, rel = seed
    ts_ms, end_ms = cd.ago_min_ms(ago_min), cd.ago_min_ms(ago_min - minutes)
    return SweptBand(
        ts_ms=ts_ms,
        px=px,
        side=side,
        profile=cast("LiqProfileId", profile),
        rel=rel,
        model_usd_m=None,
        actual_usd_m=_actual_usd_m(ts_ms, end_ms, side),
        actual_lower_bound=True,
        end_ms=end_ms,
        px_lo=px_lo,
        px_hi=px_hi,
    )


def _progress() -> CalibrationProgress:
    days, days_need, volatile_days, volatile_need, tried_min = cd.LIQ_PROGRESS
    gaps: tuple[tuple[CalibrationGap, bool], ...] = (
        ("days", days < days_need),
        ("volatile_days", volatile_days < volatile_need),
    )
    return CalibrationProgress(
        days=days,
        days_need=days_need,
        volatile_days=volatile_days,
        volatile_days_need=volatile_need,
        last_try_ms=cd.ago_min_ms(tried_min),
        blocked_by=tuple(gap for gap, short in gaps if short),
    )


def build_liq_est_block() -> LiqEstBlock:
    """样例 liq_est 块 payload：两档参数、两处共振、3 条已扫带，状态为未校准。"""
    return LiqEstBlock(
        symbol=td.SYMBOL,
        price=td.PRICE,
        as_of_ms=GENERATED_MS,
        rule_version=cd.LIQ_EST_VERSION,
        venues_used=CEX_VENUES,
        model_share_pct=cd.MODEL_SHARE_PCT,
        calibration=LiqCalibration(
            status="uncalibrated",
            as_of_ms=None,
            lift=None,
            spearman=None,
            days=cd.LIQ_DATA_DAYS,
            progress=_progress(),
        ),
        profiles=tuple(_profile(profile) for profile in LIQ_PROFILES),
        swept=tuple(_swept_band(seed) for seed in cd.SWEPT_SEEDS),
        unavailable=(DEFI_UNAVAILABLE,),
        disclaimer=cd.DISCLAIMER,
    )
