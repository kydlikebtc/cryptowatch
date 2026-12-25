"""成带与 `liq_est` 块的组装（规格 7.3 / 9.3）。"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from chain.calc.liq_est._chart import Band, build_chart, clip_to_side, top_bands
from chain.calc.liq_est._engine import history_ratio
from chain.calc.liq_est._swept import Coef, swept_bands
from chain.calc.liq_est.types import (
    CalibrationAttempt,
    CalibrationResult,
    LiqEstInputs,
    LiqEstState,
)
from chain.calc.mathx import percentile
from chain.calc.venues import MIX_STALE, stale_item
from chain.rules import LiqEstRules
from common.logging import get_logger
from contract import (
    CEX_VENUES,
    LIQ_PROFILES,
    CalibrationStatus,
    CexVenue,
    LeverageWeight,
    LiqBand,
    LiqCalibration,
    LiqEstBin,
    LiqEstBlock,
    LiqProfile,
    LiqProfileId,
    PositionSide,
    UnavailableItem,
    VenueMmr,
)
from contract.liq_est import CalibrationProgress

__all__ = ["build_liq_est_block"]

_log = get_logger(__name__)
_DAY_MS: Final = 86_400_000
_PCT: Final = 100.0
_USD_PER_M: Final = 1e6
_REL_DP: Final = 2
_USD_M_DP: Final = 4
_SHARE_DP: Final = 2
_METRIC_DP: Final = 4
_SHARE_PROFILE: Final[LiqProfileId] = "major"
"""`model_share_pct` 用的档：窗口最长、在场量最大。"""

_Raw = dict[PositionSide, dict[int, float]]


@dataclass(frozen=True, slots=True)
class _Merged:
    """一档合成之后的结果：参与场所与各价位桶的名义额（已乘权重与折扣）。"""

    profile: LiqProfileId
    venues: tuple[CexVenue, ...]
    raw: _Raw

    def total(self) -> float:
        return math.fsum(usd for side in self.raw.values() for usd in side.values())


def build_liq_est_block(inputs: LiqEstInputs, rules: LiqEstRules) -> LiqEstBlock:
    """组装整个块（纯函数）。

    - 相对强度以**该档**现价 ± `range_pct` 内的最大桶值为 100；bands 按 $50 桶平滑后取峰，
      bins 按 `out_bin_usd` 汇总后重新归一。
    - `calibration.status`：没有结果为 uncalibrated；结果的规则版本与当前不符、或超过
      `calibration.max_age_days` 为 stale；两者都按未校准对待，`amount_m` / `model_usd_m` 为 null，
      `disclaimer` 用未校准的那句。
    - `swept` 只列被扫前达到 med 以上的带；同档同侧相邻价位连续几个桶被扫的合并成一条，`ts_ms`
      取第一个桶、`end_ms` 取最后一个，`px` 是最重的一档、`px_lo` / `px_hi` 是整段价位；
      至多 `swept.max_items` 条，按 `ts_ms` 降序。
    - `actual_usd_m`：从首桶到末桶、前后各加 `actual_window_min` 分钟，同侧各所实际强平额合计；
      含抽样流或有断流分钟时 `actual_lower_bound=true`；`liq_minutes` 为 None 时为 null。
    - `model_share_pct` = major 档在场名义额 ÷（参与场所 OI × 现价）× 100。
    - `as_of_ms` 取状态的 `cursor_ms`；没有状态取 `now_ms`。
    - `inputs.lagging` 里的场所不参与合成，在 `unavailable` 里各给一条 `venue_stale:<venue>`。
    - 带与桶只画现价该有的一侧：多头强平在现价下方、空头在上方，另一侧的早该触价移除。
    """
    status = _status(inputs, rules)
    fitted = inputs.calibration if status == "calibrated" else None
    venues = {name: _participants(name, inputs, rules) for name in LIQ_PROFILES}
    coef = _coefficients(venues, fitted, rules)
    at = None if inputs.price is None else math.floor(inputs.price / rules.bands.model_bin_usd)
    merged = {name: _merge(name, venues[name], inputs.state, coef, at) for name in LIQ_PROFILES}
    hot = _resonant_bins(merged, inputs.price, rules)
    profiles = tuple(_profile(merged[name], inputs, fitted, hot, rules) for name in LIQ_PROFILES)
    used = tuple(v for v in CEX_VENUES if any(v in names for names in venues.values()))
    share = _model_share(merged[_SHARE_PROFILE], inputs, rules)
    swept = swept_bands(inputs, coef, rules, calibrated=fitted is not None)
    _log.debug(
        "liq_est_block_built", status=status, venues=venues, model_share_pct=share,
        bands={p.id: len(p.bands) for p in profiles}, swept=len(swept),
        swept_multi_bucket=sum(1 for band in swept if band.end_ms != band.ts_ms),
    )  # fmt: skip
    if share is not None and share > _PCT:
        _log.warning("liq_est_share_above_oi", model_share_pct=share, venues=venues)
    cursor_ms = inputs.state.cursor_ms if inputs.state is not None else 0
    return LiqEstBlock(
        symbol=inputs.symbol,
        price=inputs.price,
        as_of_ms=cursor_ms or inputs.now_ms,
        rule_version=rules.rule_version,
        venues_used=used,
        model_share_pct=share,
        calibration=_calibration(inputs, status, rules),
        profiles=profiles,
        swept=swept,
        unavailable=(
            *(UnavailableItem(id=u.id, title=u.title, reason=u.reason) for u in rules.unavailable),
            *(stale_item(venue, MIX_STALE) for venue in inputs.lagging),
        ),
        disclaimer=rules.disclaimer if fitted is None else rules.disclaimer_calibrated,
    )


def _status(inputs: LiqEstInputs, rules: LiqEstRules) -> CalibrationStatus:
    """规则已变或结果过旧的「已校准」降为 stale；其余照实给。"""
    result = inputs.calibration
    if result is None or result.status == "uncalibrated":
        return "uncalibrated"
    age_ms = inputs.now_ms - result.as_of_ms
    if (
        result.status == "stale"
        or result.rule_version != rules.rule_version
        or age_ms > rules.calibration.max_age_days * _DAY_MS
    ):
        _log.info("liq_est_calibration_stale", result_version=result.rule_version,
                  rule_version=rules.rule_version, age_days=age_ms / _DAY_MS)  # fmt: skip
        return "stale"
    return "calibrated"


def _calibration(
    inputs: LiqEstInputs, status: CalibrationStatus, rules: LiqEstRules
) -> LiqCalibration:
    result, progress = inputs.calibration, _progress(inputs.attempt, status, rules)
    if result is None:
        return LiqCalibration(
            status=status, as_of_ms=None, lift=None, spearman=None, days=None, progress=progress
        )
    return LiqCalibration(
        status=status,
        as_of_ms=result.as_of_ms,
        lift=None if result.lift is None else round(result.lift, _METRIC_DP),
        spearman=None if result.spearman is None else round(result.spearman, _METRIC_DP),
        days=result.days,
        progress=progress,
    )


def _progress(
    attempt: CalibrationAttempt | None, status: CalibrationStatus, rules: LiqEstRules
) -> CalibrationProgress | None:
    """积累进度；没尝试过、或那次用的是另一版规则（门槛不同，不能混着说）时为 None。

    校准结果还有效时，最近一次重新尝试没通过不算障碍：它没有影响正在用的结果，原因在日志里。
    """
    if attempt is None or attempt.rule_version != rules.rule_version:
        return None
    return CalibrationProgress(
        days=attempt.days,
        days_need=rules.calibration.min_days,
        volatile_days=attempt.volatile_days,
        volatile_days_need=rules.calibration.min_volatile_days,
        last_try_ms=attempt.last_try_ms,
        blocked_by=() if status == "calibrated" else attempt.blocked_by,
    )


def _participants(
    profile: LiqProfileId, inputs: LiqEstInputs, rules: LiqEstRules
) -> tuple[CexVenue, ...]:
    """OI 历史覆盖够窗口、行情也没断的场所（顺序同 `CEX_VENUES`）；其余不参与该档合成。"""
    if inputs.state is None:
        return ()
    ratios = {
        track.venue: history_ratio(track.counts, rules, profile)
        for track in inputs.state.tracks
        if track.profile == profile
    }
    return tuple(
        venue
        for venue in CEX_VENUES
        if venue in inputs.mmr
        and venue not in inputs.lagging
        and ratios.get(venue, 0.0) >= rules.min_history_ratio
    )


def _leverage(
    profile: LiqProfileId, fitted: CalibrationResult | None, rules: LiqEstRules
) -> tuple[tuple[float, float], ...]:
    """`(杠杆, 权重)`：校准有效时用拟合值，否则用规则文件的先验。"""
    weights = dict(fitted.weights) if fitted is not None else {}
    return weights.get(profile) or tuple(
        (tier.lev, tier.w) for tier in rules.profiles[profile].leverage
    )


def _coefficients(
    venues: Mapping[LiqProfileId, Sequence[CexVenue]],
    fitted: CalibrationResult | None,
    rules: LiqEstRules,
) -> Coef:
    """系数 = 杠杆权重 × 总量折扣（未校准时折扣为 1，只影响绝对值，不对外）。

    没有自己强平数据的场所沿用拟合场所的折扣。
    """
    weights = {name: dict(_leverage(name, fitted, rules)) for name in LIQ_PROFILES}
    discounts: dict[LiqProfileId, dict[CexVenue, float]] = {}
    if fitted is not None:
        by_profile = dict(fitted.profile_discounts)
        discounts = {name: dict(by_profile.get(name) or fitted.discounts) for name in LIQ_PROFILES}

    def coef(profile: LiqProfileId, venue: CexVenue, lev: float) -> float:
        if venue not in venues[profile]:
            return 0.0
        weight = weights[profile].get(lev, 0.0)
        known = discounts.get(profile)
        if known is None:
            return weight
        return weight * known.get(venue, known.get(rules.calibration.fit_venue, 0.0))

    return coef


def _merge(
    profile: LiqProfileId,
    venues: tuple[CexVenue, ...],
    state: LiqEstState | None,
    coef: Coef,
    price_bin: int | None,
) -> _Merged:
    """各所合成一张图；`price_bin` 是现价所在的桶，落在现价错误一侧的格子不要。"""
    raw: _Raw = {"long": {}, "short": {}}
    for book in state.books if state is not None else ():
        factor = coef(profile, book.venue, book.lev) * book.scale
        if book.profile != profile or factor <= 0:
            continue
        side = raw[book.side]
        for index, _, _, usd in book.cells:
            if price_bin is None or _right_side(book.side, index, price_bin):
                side[index] = side.get(index, 0.0) + usd * factor
    return _Merged(profile, venues, raw)


def _right_side(side: PositionSide, index: int, price_bin: int) -> bool:
    """多头强平价不高于现价、空头不低于现价；现价所在的那个桶两侧都算。"""
    return index <= price_bin if side == "long" else index >= price_bin


def _coarse(merged: _Merged, price: float, width: float, rules: LiqEstRules) -> _Raw:
    """现价 ± `range_pct` 内的名义额按较宽的桶汇总；键是新桶宽下的序号。"""
    model, spread = rules.bands.model_bin_usd, rules.bands.range_pct / _PCT
    lo, hi = price * (1 - spread), price * (1 + spread)
    out: _Raw = {"long": {}, "short": {}}
    for side, values in merged.raw.items():
        for index, usd in sorted(values.items()):
            if usd > 0 and lo <= index * model <= hi:
                at = math.floor(index * model / width)
                out[side][at] = out[side].get(at, 0.0) + usd
    return out


def _resonant_bins(
    merged: Mapping[LiqProfileId, _Merged], price: float | None, rules: LiqEstRules
) -> frozenset[tuple[PositionSide, int]]:
    """两档都进各自前 `top_pct`% 的 `(侧, 桶)`。"""
    if price is None:
        return frozenset()
    tops: list[set[tuple[PositionSide, int]]] = []
    for item in merged.values():
        coarse = _coarse(item, price, rules.resonance.bin_usd, rules)
        cells = {(side, at): usd for side, values in coarse.items() for at, usd in values.items()}
        cut = percentile(list(cells.values()), _PCT - rules.resonance.top_pct)
        tops.append({key for key, usd in cells.items() if cut is not None and usd >= cut})
    return frozenset(set.intersection(*tops))


def _profile(
    merged: _Merged,
    inputs: LiqEstInputs,
    fitted: CalibrationResult | None,
    hot: frozenset[tuple[PositionSide, int]],
    rules: LiqEstRules,
) -> LiqProfile:
    name, rule = merged.profile, rules.profiles[merged.profile]
    bands: tuple[LiqBand, ...] = ()
    bins: tuple[LiqEstBin, ...] = ()
    if inputs.price is not None and merged.total() > 0:
        at = math.floor(inputs.price / rules.bands.model_bin_usd)
        chart = build_chart(merged.raw, inputs.price, rules)
        bands = tuple(
            _liq_band(
                clip_to_side(band, at),
                chart.rel(band.value),
                merged,
                hot,
                rules,
                calibrated=bool(fitted),
            )
            for band in top_bands(chart, rules)
        )
        bins = _bins(_coarse(merged, inputs.price, rules.bands.out_bin_usd, rules), rules)
    return LiqProfile(
        id=name,
        window_h=float(rule.window_h),
        half_life_h=rule.half_life_h,
        leverage=tuple(LeverageWeight(lev=lev, w=w) for lev, w in _leverage(name, fitted, rules)),
        mmr=tuple(VenueMmr(venue=venue, mmr=inputs.mmr[venue]) for venue in merged.venues),
        bands=bands,
        bins=bins,
    )


def _liq_band(
    band: Band,
    rel: float,
    merged: _Merged,
    hot: frozenset[tuple[PositionSide, int]],
    rules: LiqEstRules,
    *,
    calibrated: bool,
) -> LiqBand:
    width, wide = rules.bands.model_bin_usd, rules.resonance.bin_usd
    inside = range(band.first, band.last + 1)
    amount = math.fsum(merged.raw[band.side].get(index, 0.0) for index in inside)
    return LiqBand(
        px_lo=band.first * width,
        px_hi=(band.last + 1) * width,
        side=band.side,
        rel=round(rel, _REL_DP),
        strength=band.strength,
        amount_m=round(amount / _USD_PER_M, _USD_M_DP) if calibrated else None,
        resonance=any((band.side, math.floor(i * width / wide)) in hot for i in inside),
    )


def _bins(coarse: _Raw, rules: LiqEstRules) -> tuple[LiqEstBin, ...]:
    """按 `out_bin_usd` 汇总后以两侧最大值为 100 重新归一。"""
    peak = max((usd for values in coarse.values() for usd in values.values()), default=0.0)
    return tuple(
        LiqEstBin(
            px=at * rules.bands.out_bin_usd,
            long_rel=round(coarse["long"].get(at, 0.0) / peak * _PCT, _REL_DP),
            short_rel=round(coarse["short"].get(at, 0.0) / peak * _PCT, _REL_DP),
        )
        for at in sorted({*coarse["long"], *coarse["short"]})
    )


def _model_share(merged: _Merged, inputs: LiqEstInputs, rules: LiqEstRules) -> float | None:
    """在场名义额 ÷（参与场所 OI × 现价）× 100，恒按规则文件的先验权重、不乘折扣；算不出为 None。"""
    if inputs.price is None or inputs.state is None or not merged.venues:
        return None
    if any(venue not in inputs.oi_base for venue in merged.venues):
        return None
    oi_usd = math.fsum(inputs.oi_base[venue] for venue in merged.venues) * inputs.price
    weights = {tier.lev: tier.w for tier in rules.profiles[merged.profile].leverage}
    held = math.fsum(
        weights.get(book.lev, 0.0) * book.total_usd * book.scale
        for book in inputs.state.books
        if book.profile == merged.profile and book.venue in merged.venues
    )
    return round(held / oi_usd * _PCT, _SHARE_DP) if oi_usd > 0 else None
