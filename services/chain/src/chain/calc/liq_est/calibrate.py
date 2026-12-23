"""校准工具（规格 7.4）：非负最小二乘拟合、走步验证、门槛判定。纯 Python，不引入数值库。"""

from __future__ import annotations

import math
import random
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import product
from typing import Final

from chain.calc.liq_est._engine import STEP_MS
from chain.calc.liq_est._metrics import (
    PricePath,
    band_lift,
    day_ranges_pct,
    new_extremes,
    spearman,
)
from chain.calc.liq_est._nnls import nnls
from chain.calc.liq_est._sample import SIDES, Actuals, Replay, collect_actuals, replay
from chain.calc.liq_est.types import CalibrationInputs, CalibrationResult
from chain.rules import LiqEstRules
from common.logging import get_logger
from contract import CEX_VENUES, LIQ_PROFILES, CexVenue, LiqProfileId

__all__ = ["calibrate", "nnls"]

_log = get_logger(__name__)
_HOUR_MS: Final = 3_600_000
_DAY_MS: Final = 24 * _HOUR_MS
_FIT_PROFILE: Final[LiqProfileId] = "major"
"""网格搜索与样本外指标用的档：窗口长、杠杆档全（5 个未知数）。"""
_SNAPSHOT_MS: Final = 6 * _HOUR_MS
"""检验窗里每隔这么久取一次带。"""
_CONTROL_SPREAD: Final = (0.5, 1.5)
"""对照组的随机价位：带的距离乘以这个区间里的均匀随机数。"""
_TIE: Final = 1e-9
"""残差改善不到 ‖b‖² 的这个比例算打平，保留先出现的（规则文件自己的参数排第一）。"""


@dataclass(frozen=True, slots=True)
class _Params:
    """网格里的一组参数。"""

    half_life_h: float
    taker_clip: tuple[float, float]
    noise_oi_pct: float


@dataclass(frozen=True, slots=True)
class _Windows:
    """拟合窗 `[train_ms, test_ms)` 与检验窗 `[test_ms, end_ms)`；数据太短时没有检验窗。"""

    train_ms: int
    test_ms: int
    end_ms: int


@dataclass(frozen=True, slots=True)
class _Fit:
    """一组参数的拟合结果；`unseen` 是拟合窗里一次都没被扫到的杠杆档，它们的系数恒为 0。"""

    params: _Params
    rules: LiqEstRules
    coefs: tuple[float, ...]
    unseen: tuple[float, ...]


def calibrate(inputs: CalibrationInputs, rules: LiqEstRules) -> CalibrationResult:
    """在历史上拟合杠杆权重与折扣，用样本外窗口检验，按门槛给出状态。

    前 `train_days` 天拟合、后 `test_days` 天检验；先在 `fit_venue` 上拟合权重，其余场所只拟合折扣；
    半衰期、主动占比截断、噪声门槛做网格搜索。对照组的随机价位用固定种子，结果可复现。
    样本天数不足 `min_days` 或大波动日不足 `min_volatile_days` 时
    **一律不给 calibrated**，原因写进 `reasons`。

    线上模型按规则文件的参数推进，所以网格选中的参数与规则文件不同时同样不给 calibrated：先把
    选中的参数写进规则文件（换版本号）、重建状态，再跑一次。某个杠杆档在拟合窗里一次都没被扫到时，
    它的权重无从拟合（系数 0 不等于没有这样的仓位），也不给 calibrated。
    """
    cal = rules.calibration
    actual = collect_actuals(inputs.liq_minutes, inputs.liq_orders)
    path = PricePath.of(inputs.buckets, cal.fit_venue)
    seen = actual.observed.get(cal.fit_venue, frozenset()) & frozenset(path.opens)
    days = len(seen) * STEP_MS // _DAY_MS
    ranges = day_ranges_pct(path, frozenset(at // _DAY_MS for at in seen))
    volatile = sum(1 for value in ranges if value > cal.volatile_day_pct)
    reasons = _sample_reasons(days, volatile, rules)
    if not seen:
        return _result(inputs, rules, days, reasons=(*reasons, "拟合场所没有实际强平数据"))
    windows = _windows(seen, rules)
    fit = _search(inputs, actual, windows, rules)
    if math.fsum(fit.coefs) <= 0:
        return _result(inputs, rules, days, fit, reasons=(*reasons, "拟合系数全为零"))
    return _evaluate(inputs, rules, days, reasons, actual, path, windows, fit)


def _sample_reasons(days: int, volatile: int, rules: LiqEstRules) -> tuple[str, ...]:
    cal = rules.calibration
    out: list[str] = []
    if days < cal.min_days:
        out.append(f"实际强平数据只有 {days} 天，不足 {cal.min_days} 天")
    if volatile < cal.min_volatile_days:
        out.append(
            f"振幅超过 {cal.volatile_day_pct:g}% 的交易日只有 {volatile} 天，"
            f"不足 {cal.min_volatile_days} 天"
        )
    return tuple(out)


def _windows(seen: frozenset[int], rules: LiqEstRules) -> _Windows:
    """检验窗取最后 `test_days` 天；留给拟合的不足一天时全部用来拟合、不检验。"""
    end_ms = max(seen) + STEP_MS
    test_ms = end_ms - rules.calibration.test_days * _DAY_MS
    if min(seen) > test_ms - _DAY_MS:
        return _Windows(min(seen), end_ms, end_ms)
    return _Windows(test_ms - rules.calibration.train_days * _DAY_MS, test_ms, end_ms)


def _own_params(rules: LiqEstRules) -> _Params:
    return _Params(
        rules.profiles[_FIT_PROFILE].half_life_h,
        (rules.taker_share.lo, rules.taker_share.hi),
        rules.noise.oi_pct,
    )


def _candidates(rules: LiqEstRules) -> Iterator[_Params]:
    """规则文件自己的参数在前，网格的其余组合在后。"""
    own, grid = _own_params(rules), rules.calibration.grid
    yield own
    for half_life_h, clip, noise in product(grid.half_life_h, grid.taker_clip, grid.noise_oi_pct):
        params = _Params(half_life_h, clip, noise)
        if params != own:
            yield params


def _with_params(rules: LiqEstRules, params: _Params) -> LiqEstRules:
    """换上一组候选参数的规则（只在校准里用，不落盘）。"""
    major = rules.profiles[_FIT_PROFILE].model_copy(update={"half_life_h": params.half_life_h})
    lo, hi = params.taker_clip
    return rules.model_copy(
        update={
            "profiles": {**rules.profiles, _FIT_PROFILE: major},
            "taker_share": rules.taker_share.model_copy(update={"lo": lo, "hi": hi}),
            "noise": rules.noise.model_copy(update={"oi_pct": params.noise_oi_pct}),
        }
    )


def _search(
    inputs: CalibrationInputs, actual: Actuals, windows: _Windows, rules: LiqEstRules
) -> _Fit:
    """在拟合场所的拟合窗上逐组重放并做非负最小二乘，取残差最小的一组。"""
    venue = rules.calibration.fit_venue
    best: _Fit | None = None
    best_error = math.inf
    for params in _candidates(rules):
        trial = _with_params(rules, params)
        run = replay(inputs, trial, _FIT_PROFILE, venues=(venue,))
        rows, target = _design(run, actual, venue, windows)
        coefs = nnls(rows, target)
        error = math.fsum(
            (math.fsum(a * x for a, x in zip(row, coefs, strict=True)) - b) ** 2
            for row, b in zip(rows, target, strict=True)
        )
        tie = _TIE * math.fsum(b * b for b in target)
        _log.debug("liq_calibrate_trial", half_life_h=params.half_life_h, clip=params.taker_clip,
                   noise=params.noise_oi_pct, rows=len(rows), error=error, coefs=coefs)  # fmt: skip
        if best is None or error < best_error - tie:
            unseen = tuple(lev for i, lev in enumerate(run.levs) if not any(r[i] for r in rows))
            best, best_error = _Fit(params, trial, coefs, unseen), error
    if best is None:
        raise ValueError("网格为空")
    return best


def _design(
    run: Replay, actual: Actuals, venue: CexVenue, windows: _Windows
) -> tuple[list[tuple[float, ...]], list[float]]:
    """拟合窗内有数据的桶 × 两侧：左边是各杠杆被扫掉的名义额，右边是实际强平额。

    两边都是 0 的桶不影响结果，省略；模型没扫到而实际有强平的桶要留着，否则各组参数的残差没法比。
    """
    seen = actual.observed.get(venue, frozenset())
    nothing = (0.0,) * len(run.levs)
    rows: list[tuple[float, ...]] = []
    target: list[float] = []
    for side in SIDES:
        known = actual.usd.get((venue, side), {})
        swept = run.swept.get((venue, side), {})
        for open_ms in sorted({*known, *swept}):
            if open_ms in seen and windows.train_ms <= open_ms < windows.test_ms:
                rows.append(swept.get(open_ms, nothing))
                target.append(known.get(open_ms, 0.0))
    return (rows, target) if rows else ([nothing], [0.0])


def _normalized(run: Replay, coefs: Sequence[float]) -> tuple[tuple[float, float], ...]:
    total = math.fsum(coefs)
    return tuple((lev, coef / total) for lev, coef in zip(run.levs, coefs, strict=True))


def _discounts(
    run: Replay,
    weights: Sequence[tuple[float, float]],
    fitted: float,
    actual: Actuals,
    windows: _Windows,
    rules: LiqEstRules,
) -> tuple[tuple[CexVenue, float], ...]:
    """各所的总量折扣：拟合场所取系数之和，其余固定权重只拟合一个数；没有强平数据的场所不列。"""
    out: list[tuple[CexVenue, float]] = []
    for venue in CEX_VENUES:
        if venue == rules.calibration.fit_venue:
            out.append((venue, fitted))
        elif actual.observed.get(venue):
            rows, target = _design(run, actual, venue, windows)
            blended = [
                (math.fsum(w * usd for (_, w), usd in zip(weights, row, strict=True)),)
                for row in rows
            ]
            out.append((venue, nnls(blended, target)[0]))
    return tuple(out)


def _evaluate(
    inputs: CalibrationInputs,
    rules: LiqEstRules,
    days: int,
    reasons: tuple[str, ...],
    actual: Actuals,
    path: PricePath,
    windows: _Windows,
    fit: _Fit,
) -> CalibrationResult:
    """两档各定权重与折扣，算样本外指标，对照门槛。"""
    cal = rules.calibration
    venues = tuple(v for v in CEX_VENUES if any(b.venue == v for b in inputs.buckets))
    major_weights = dict(zip(_levs(rules, _FIT_PROFILE), fit.coefs, strict=True))
    main = replay(
        inputs, fit.rules, _FIT_PROFILE, venues=venues,
        weights={lev: w / math.fsum(fit.coefs) for lev, w in major_weights.items()},
        snapshot_ms=range(windows.test_ms, windows.end_ms, _SNAPSHOT_MS),
    )  # fmt: skip
    weights: dict[LiqProfileId, tuple[tuple[float, float], ...]] = {}
    discounts: dict[LiqProfileId, tuple[tuple[CexVenue, float], ...]] = {}
    for profile in LIQ_PROFILES:
        run = main if profile == _FIT_PROFILE else replay(inputs, fit.rules, profile, venues=venues)
        coefs = fit.coefs if profile == _FIT_PROFILE else (
            nnls(*_design(run, actual, cal.fit_venue, windows))
        )  # fmt: skip
        if math.fsum(coefs) <= 0:
            continue
        weights[profile] = _normalized(run, coefs)
        discounts[profile] = _discounts(
            run, weights[profile], math.fsum(coefs), actual, windows, rules
        )
    rng = random.Random(cal.random_seed)  # noqa: S311 —— 固定种子的对照组，与安全无关
    known = dict(discounts[_FIT_PROFILE])
    corr = _bucket_correlation(main, dict(weights[_FIT_PROFILE]), known, actual, path, windows)
    lift = band_lift(
        main.snapshots, known, path, actual, rules, lambda: rng.uniform(*_CONTROL_SPREAD)
    )
    failures = (*reasons, *_gate_reasons(lift, corr, fit, rules))
    if len(weights) < len(LIQ_PROFILES):
        failures = (*failures, "有一档的拟合系数全为零")
    return _result(inputs, rules, days, fit, lift=lift, corr=corr, weights=weights,
                   discounts=discounts, reasons=failures)  # fmt: skip


def _levs(rules: LiqEstRules, profile: LiqProfileId) -> tuple[float, ...]:
    return tuple(tier.lev for tier in rules.profiles[profile].leverage)


def _bucket_correlation(
    run: Replay,
    weights: Mapping[float, float],
    discounts: Mapping[CexVenue, float],
    actual: Actuals,
    path: PricePath,
    windows: _Windows,
) -> float | None:
    """检验窗里创 24 小时新高 / 新低的桶：预计额与实际额（各所合计）的秩相关。"""
    predicted: list[float] = []
    observed: list[float] = []
    for open_ms, side in new_extremes(path, windows.test_ms, windows.end_ms):
        venues = [v for v in discounts if open_ms in actual.observed.get(v, frozenset())]
        if not venues:
            continue
        predicted.append(
            math.fsum(
                discounts[venue] * weights[lev] * usd
                for venue in venues
                for lev, usd in zip(
                    run.levs, run.swept.get((venue, side), {}).get(open_ms, ()), strict=False
                )
            )
        )
        observed.append(
            math.fsum(actual.usd.get((venue, side), {}).get(open_ms, 0.0) for venue in venues)
        )
    return spearman(predicted, observed)


def _gate_reasons(
    lift: float | None, corr: float | None, fit: _Fit, rules: LiqEstRules
) -> tuple[str, ...]:
    cal, params = rules.calibration, fit.params
    out: list[str] = []
    if lift is None:
        out.append("样本外没有足够的触及，算不出命中提升")
    elif lift < cal.min_lift:
        out.append(f"样本外命中提升 {lift:.2f} 倍，不足 {cal.min_lift:g} 倍")
    if corr is None:
        out.append("样本外创新高 / 新低的桶太少，算不出相关系数")
    elif corr < cal.min_spearman:
        out.append(f"样本外相关系数 {corr:.2f}，不足 {cal.min_spearman:g}")
    if fit.unseen:
        levs = "、".join(f"{lev:g}×" for lev in fit.unseen)
        out.append(f"拟合窗里没有扫到过 {levs} 的估算仓位，这几档的权重无从拟合")
    if params != _own_params(rules):
        lo, hi = params.taker_clip
        out.append(
            f"网格选中的参数与规则文件不同（半衰期 {params.half_life_h:g} 小时、"
            f"主动占比截断 {lo:g}–{hi:g}、噪声门槛 {params.noise_oi_pct:g}%）："
            "写进规则文件并重建状态后再校准"
        )
    return tuple(out)


def _result(
    inputs: CalibrationInputs,
    rules: LiqEstRules,
    days: int,
    fit: _Fit | None = None,
    *,
    reasons: tuple[str, ...],
    lift: float | None = None,
    corr: float | None = None,
    weights: Mapping[LiqProfileId, tuple[tuple[float, float], ...]] | None = None,
    discounts: Mapping[LiqProfileId, tuple[tuple[CexVenue, float], ...]] | None = None,
) -> CalibrationResult:
    by_profile = discounts or {}
    result = CalibrationResult(
        status="uncalibrated" if reasons else "calibrated",
        rule_version=rules.rule_version,
        as_of_ms=inputs.now_ms,
        days=days,
        lift=lift,
        spearman=corr,
        discounts=tuple(sorted(by_profile.get(_FIT_PROFILE, ()))),
        weights=tuple((weights or {}).items()),
        half_life_h=None if fit is None else fit.params.half_life_h,
        taker_clip=None if fit is None else fit.params.taker_clip,
        noise_oi_pct=None if fit is None else fit.params.noise_oi_pct,
        reasons=reasons,
        profile_discounts=tuple(by_profile.items()),
    )
    _log.info("liq_calibrate_done", status=result.status, days=days, lift=lift, spearman=corr,
              weights=result.weights, discounts=result.discounts, reasons=reasons)  # fmt: skip
    return result
