"""P2 样例：range 块（4H / 1H 箱体 + 波段）与 pivots 块（三级已确认拐点）。"""

from __future__ import annotations

import statistics
from typing import Final

from contract.pivots import (
    PendingPivot,
    PivotContext,
    PivotLevel,
    PivotPoint,
    PivotsBlock,
    Suspected,
)
from contract.range import PHASE_CODES as _PHASE_CODES
from contract.range import (
    Booster,
    Breakout,
    DevState,
    DurationStats,
    PhaseDuration,
    PrevRange,
    RangeBlock,
    RangeInfo,
    VolTag,
    WaveInfo,
    WavePhase,
    WaveRange,
    WaveSegment,
)
from contract.samples import structure_data as sd
from contract.samples import terminal_data as td
from contract.samples.data import GENERATED_MS

_HOUR_MS: Final = 3_600_000
_PCT: Final = 100.0


def ago_ms(hours: float) -> int:
    """生成时刻往前 `hours` 小时的 UTC 毫秒。"""
    return GENERATED_MS - round(hours * _HOUR_MS)


def duration_stats(durations: tuple[float, ...], cur_h: float | None, verdict: str | None
                   ) -> DurationStats:  # fmt: skip
    """历史箱体持续小时数的统计；`cur_h` 是当前箱体的箱龄，没有箱体为 None。"""
    median_h = statistics.median(durations)
    return DurationStats(
        n=len(durations),
        cur_h=cur_h,
        median_h=median_h,
        mean_h=round(statistics.fmean(durations), 2),
        min_h=min(durations),
        max_h=max(durations),
        vs_med_pct=None if cur_h is None else round((cur_h / median_h - 1) * _PCT, 2),
        verdict=verdict,
    )


def prev_range(seed: tuple[float, float, float, float, int]) -> PrevRange:
    """上一个箱体：种子依次为 起点偏移 h、终点偏移 h、上沿、下沿、破位方向。"""
    start_h, end_h, high, low, exit_dir = seed
    return PrevRange.model_validate(
        {
            "start_ms": ago_ms(start_h),
            "end_ms": ago_ms(end_h),
            "high": high,
            "low": low,
            "mid": (high + low) / 2,
            "width_usd": high - low,
            "duration_h": start_h - end_h,
            "exit_dir": exit_dir,
        }
    )


def _dev_state(high: float, low: float, vah: float, val: float) -> DevState:
    if high < td.PRICE:
        return "outside_high"
    if low > td.PRICE:
        return "outside_low"
    if vah < td.PRICE:
        return "above_vah"
    return "below_val" if val > td.PRICE else "inside"


def vol_tag(vol_rel: float) -> VolTag:
    """破位那根的量能分级。"""
    if vol_rel < sd.VOL_WARM:
        return "thin"
    return "hot" if vol_rel > sd.VOL_HOT else "warm"


def build_range_4h() -> RangeInfo:
    """样例 4H 箱体：箱内、位于价值区内、已超过历史中位数。"""
    start_h, high, low, atr, poc, vah, val = sd.BOX_4H
    width = high - low
    return RangeInfo(
        in_range=True,
        start_ms=ago_ms(start_h),
        age_h=start_h,
        wait_h=None,
        width_usd=width,
        width_atr=round(width / atr, 4),
        high=high,
        low=low,
        mid=(high + low) / 2,
        poc=poc,
        vah=vah,
        val=val,
        pos_range_pct=round((td.PRICE - low) / width * _PCT, 2),
        dev_state=_dev_state(high, low, vah, val),
        prev_range=prev_range(sd.PREV_BOX_4H),
        duration_stats=duration_stats(sd.DURATIONS_4H, start_h, sd.VERDICT_4H),
        breakout=None,
    )


def build_breakout_1h() -> Breakout:
    """样例 1H 破位：5 小时前向上破位，温和放量，尚未触及 TP1。"""
    _, end_h, high, low, exit_dir = sd.PREV_BOX_1H
    vol_rel, max_high, _ = sd.BREAKOUT_1H
    width = high - low
    return Breakout.model_validate(
        {
            "dir": exit_dir,
            "brk_px": high + sd.CONFIRM_W * width,
            "brk_ms": ago_ms(end_h),
            "tp1": high + sd.TP1_W * width,
            "tp2": high + sd.TP2_W * width,
            "vol_rel": vol_rel,
            "vol_tag": vol_tag(vol_rel),
            "age_h": end_h,
            "in_golden_window": sd.GOLDEN_H[0] <= end_h <= sd.GOLDEN_H[1],
            "ext_w": round((max_high - high) / width, 4),
            "tp1_hit": max_high >= high + sd.TP1_W * width,
            "tp2_hit": max_high >= high + sd.TP2_W * width,
            "failed": False,
            "tp1_on_break_bar": False,
        }
    )


def build_range_1h() -> RangeInfo:
    """样例 1H 箱体：无箱体（上一个 5 小时前被向上破位），带破位跟踪。"""
    return RangeInfo(
        in_range=False,
        start_ms=None,
        age_h=None,
        wait_h=sd.PREV_BOX_1H[1],
        width_usd=None,
        width_atr=None,
        high=None,
        low=None,
        mid=None,
        poc=None,
        vah=None,
        val=None,
        pos_range_pct=None,
        dev_state=None,
        prev_range=prev_range(sd.PREV_BOX_1H),
        duration_stats=duration_stats(sd.DURATIONS_1H, None, None),
        breakout=build_breakout_1h(),
    )


def _wave(range_4h: RangeInfo) -> WaveInfo:
    code, label, tip = sd.WAVE_PHASE
    cur_h, median_h, n = sd.PHASE_DURATION
    _, high, low, *_ = sd.BOX_4H
    width = high - low
    return WaveInfo(
        wave=WavePhase.model_validate(
            {
                "dir": 0,
                "phase": _PHASE_CODES.index(code) + 1,
                "phase_code": code,
                "phase_label": label,
                "tip": tip,
            }
        ),
        phase_duration=PhaseDuration(cur_h=cur_h, median_h=median_h, n=n),
        range=WaveRange(
            lo=low,
            mid=(high + low) / 2,
            hi=high,
            brk_up_px=high + sd.CONFIRM_W * width,
            brk_dn_px=low - sd.CONFIRM_W * width,
        ),
        breakout=range_4h.breakout,
        boosters=tuple(
            Booster.model_validate(
                {
                    "id": booster_id,
                    "label": name,
                    "value": value,
                    "available": value is not None,
                    "reading": reading,
                }
            )
            for booster_id, name, value, reading in sd.BOOSTERS
        ),
        history=tuple(
            WaveSegment.model_validate(
                {
                    "phase_code": phase,
                    "dir": direction,
                    "start_ms": ago_ms(start_h),
                    "end_ms": ago_ms(end_h),
                    "change_pct": change_pct,
                    "duration_h": start_h - end_h,
                }
            )
            for phase, direction, start_h, end_h, change_pct in sd.WAVE_HISTORY
        ),
    )


def build_range_block() -> RangeBlock:
    """样例 range 块 payload。"""
    range_4h = build_range_4h()
    return RangeBlock(
        range_4h=range_4h,
        range_1h=build_range_1h(),
        wave=_wave(range_4h),
        rule_version=sd.STRUCTURE_RULE_VERSION,
    )


def _context(level: str, index: int) -> PivotContext | None:
    seed = sd.PIVOT_CONTEXTS.get((level, index))
    if seed is None:
        return None
    return PivotContext(**dict(zip(PivotContext.model_fields, seed, strict=True)))


def _confirmed(level: str, rows: tuple[sd.ConfirmedSeed, ...]) -> tuple[PivotPoint, ...]:
    out: list[PivotPoint] = []
    prev_price: float | None = None
    for index, (kind, price, extreme_h, confirmed_h, atr) in enumerate(rows):
        swing = None if prev_price is None else price - prev_price
        out.append(
            PivotPoint.model_validate(
                {
                    "kind": kind,
                    "price": price,
                    "extreme_ms": ago_ms(extreme_h),
                    "confirmed_ms": ago_ms(confirmed_h),
                    "swing_pct": None
                    if swing is None or prev_price is None
                    else round(swing / prev_price * _PCT, 2),
                    "swing_atr": None if swing is None else round(abs(swing) / atr, 2),
                    "context": _context(level, index),
                }
            )
        )
        prev_price = price
    return tuple(out)


def _pivot_level(seed: sd.PivotLevelSeed) -> PivotLevel:
    level, timeframe, unit_usd, n, confirmed, pending = seed
    kind, price, extreme_h = pending
    return PivotLevel.model_validate(
        {
            "level": level,
            "timeframe": timeframe,
            "unit_usd": unit_usd,
            "n": n,
            "confirmed": _confirmed(level, confirmed),
            "pending": PendingPivot.model_validate(
                {
                    "kind": kind,
                    "price": price,
                    "ms": ago_ms(extreme_h),
                    "retrace_atr": round(abs(sd.LAST_CLOSE_4H - price) / unit_usd, 4),
                    "need_atr": n,
                }
            ),
        }
    )


def build_pivots_block() -> PivotsBlock:
    """样例 pivots 块 payload：小 / 中 / 大三级。"""
    return PivotsBlock(
        levels=tuple(_pivot_level(seed) for seed in sd.PIVOT_LEVELS),
        suspected=Suspected(available=False, reason=sd.SUSPECTED_REASON),
        rule_version=sd.STRUCTURE_RULE_VERSION,
    )
