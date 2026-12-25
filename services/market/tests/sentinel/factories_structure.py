"""结构类测试工厂：箱体、破位、波段、拐点（默认是一个 96,000 – 98,000 的 4H 箱体）。

所有工厂都返回不可变的契约对象；破位的三个价位按已验证系数 0.25 / 0.75 / 1.15 算出。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from contract import (
    BOOSTER_IDS,
    PHASE_CODES,
    Breakout,
    DevState,
    PhaseCode,
    PivotContext,
    PivotKind,
    PivotLevelName,
    PivotPoint,
    PivotsBlock,
    RangeBlock,
    RangeInfo,
    TrackedBreakout,
    VolTag,
    WaveInfo,
    WaveSegment,
)

__all__ = [
    "HIGH",
    "LOW",
    "T0",
    "H",
    "box",
    "breakout",
    "broken",
    "never_boxed",
    "pivot",
    "pivots_block",
    "prior",
    "range_block",
    "segment",
    "wave",
]

T0 = 1_797_638_400_000  # 2026-12-18 00:00 UTC：同时是 15m / 1H / 4H / 1D 的边界
H = 3_600_000
HIGH = 98_000.0
LOW = 96_000.0
_PIVOT_TF = {"small": "4h", "mid": "1d", "large": "1w"}
_PIVOT_N = {"small": 2.0, "mid": 2.0, "large": 1.5}


# ---------------------------------------------------------------- 箱体 / 破位 / 波段
def breakout(
    direction: Literal[1, -1] = 1,
    *,
    high: float = HIGH,
    low: float = LOW,
    brk_ms: int = T0,
    age_h: float = 1.0,
    vol_rel: float | None = 1.8,
    vol_tag: VolTag | None = "warm",
    tp1_hit: bool = False,
    tp2_hit: bool = False,
    failed: bool = False,
    ext_w: float = 0.3,
    tp1_on_break_bar: bool | None = None,
) -> Breakout:
    """箱体 [low, high] 的一次破位；三个价位按已验证系数 0.25 / 0.75 / 1.15 算出。"""
    width = high - low
    edge = high if direction == 1 else low
    return Breakout.model_validate(
        {
            "dir": direction,
            "brk_px": edge + direction * 0.25 * width,
            "brk_ms": brk_ms,
            "tp1": edge + direction * 0.75 * width,
            "tp2": edge + direction * 1.15 * width,
            "vol_rel": vol_rel,
            "vol_tag": vol_tag,
            "age_h": age_h,
            "in_golden_window": 8 <= age_h <= 24,
            "ext_w": ext_w,
            "tp1_hit": tp1_hit,
            "tp2_hit": tp2_hit,
            "failed": failed,
            "tp1_on_break_bar": tp1_on_break_bar,
        }
    )


def _stats(cur_h: float | None) -> dict[str, Any]:
    return {
        "n": 6,
        "cur_h": cur_h,
        "median_h": 40.0,
        "mean_h": 42.0,
        "min_h": 24.0,
        "max_h": 72.0,
        "vs_med_pct": None if cur_h is None else (cur_h / 40.0 - 1) * 100,
        "verdict": None if cur_h is None else "接近历史中位数",
    }


def _prev_range(
    start_ms: int, end_ms: int, high: float, low: float, exit_dir: int
) -> dict[str, Any]:
    return {
        "start_ms": start_ms,
        "end_ms": end_ms,
        "high": high,
        "low": low,
        "mid": (high + low) / 2,
        "width_usd": high - low,
        "duration_h": (end_ms - start_ms) / H,
        "exit_dir": exit_dir,
    }


def box(
    *,
    start_ms: int = T0 - 40 * H,
    high: float = HIGH,
    low: float = LOW,
    age_h: float = 40.0,
    dev_state: DevState | None = "inside",
    pos_range_pct: float | None = 50.0,
    with_profile: bool = True,
    prior_breakout: TrackedBreakout | None = None,
) -> RangeInfo:
    """箱内的 `RangeInfo`；`prior_breakout` 是仍在跟踪的上一次破位（口径开关打开时才有）。"""
    width = high - low
    return RangeInfo.model_validate(
        {
            "in_range": True,
            "start_ms": start_ms,
            "age_h": age_h,
            "wait_h": None,
            "width_usd": width,
            "width_atr": 2.5,
            "high": high,
            "low": low,
            "mid": (high + low) / 2,
            "poc": low + 0.5 * width if with_profile else None,
            "vah": low + 0.75 * width if with_profile else None,
            "val": low + 0.25 * width if with_profile else None,
            "pos_range_pct": pos_range_pct,
            "dev_state": dev_state,
            "prev_range": None,
            "duration_stats": _stats(age_h),
            "breakout": None,
            "prior_breakout": prior_breakout,
        }
    )


def prior(
    brk: Breakout, *, box_start_ms: int = T0 - 40 * H, high: float = HIGH, low: float = LOW
) -> TrackedBreakout:
    """新箱体旁边仍在跟踪的旧破位，连同被它结束的箱体 [low, high]。"""
    return TrackedBreakout.model_validate(
        {
            "range": _prev_range(box_start_ms, brk.brk_ms, high, low, brk.dir),
            "breakout": brk,
        }
    )


def broken(
    brk: Breakout | None,
    *,
    box_start_ms: int = T0 - 40 * H,
    high: float = HIGH,
    low: float = LOW,
    wait_h: float | None = None,
    with_prev: bool = True,
) -> RangeInfo:
    """无箱体的 `RangeInfo`：上一个箱体 [low, high] 已被破位；`brk` 为 None 即破位后流程已结束。"""
    end_ms = brk.brk_ms if brk is not None else T0
    exit_dir = brk.dir if brk is not None else 1
    waited = wait_h if wait_h is not None else (brk.age_h if brk is not None else 30.0)
    return RangeInfo.model_validate(
        {
            "in_range": False,
            "start_ms": None,
            "age_h": None,
            "wait_h": waited if with_prev else None,
            "width_usd": None,
            "width_atr": None,
            "high": None,
            "low": None,
            "mid": None,
            "poc": None,
            "vah": None,
            "val": None,
            "pos_range_pct": None,
            "dev_state": None,
            "prev_range": _prev_range(box_start_ms, end_ms, high, low, exit_dir)
            if with_prev
            else None,
            "duration_stats": _stats(None),
            "breakout": brk,
        }
    )


def never_boxed() -> RangeInfo:
    """从未出现过箱体的 `RangeInfo`。"""
    return broken(None, with_prev=False)


def segment(
    phase_code: PhaseCode, start_ms: int, end_ms: int, direction: int = 0, change_pct: float = 0.4
) -> WaveSegment:
    return WaveSegment.model_validate(
        {
            "phase_code": phase_code,
            "dir": direction,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "change_pct": change_pct,
            "duration_h": (end_ms - start_ms) / H,
        }
    )


def wave(
    phase_code: PhaseCode | None = "mature",
    *,
    direction: int = 0,
    label: str | None = None,
    history: Sequence[WaveSegment] = (),
    brk: Breakout | None = None,
    cur_h: float | None = 6.0,
    tip: str = "",
    with_range: bool = True,
    high: float = HIGH,
    low: float = LOW,
) -> WaveInfo:
    """波段信息；`phase_code=None` 是「等待新箱体」的空阶段。"""
    labels = dict(zip(PHASE_CODES, ("箱体形成中", "箱体成熟", "破位确认", "流畅延伸", "目标达成",
                                    "破位失败"), strict=True))  # fmt: skip
    width = high - low
    return WaveInfo.model_validate(
        {
            "wave": {
                "dir": direction,
                "phase": None if phase_code is None else PHASE_CODES.index(phase_code) + 1,
                "phase_code": phase_code,
                "phase_label": label
                or ("等待新箱体" if phase_code is None else labels[phase_code]),
                "tip": tip,
            },
            "phase_duration": {
                "cur_h": None if phase_code is None else cur_h,
                "median_h": 20.0,
                "n": 5,
            },
            "range": {
                "lo": low,
                "mid": (high + low) / 2,
                "hi": high,
                "brk_up_px": high + 0.25 * width,
                "brk_dn_px": low - 0.25 * width,
            }
            if with_range
            else None,
            "breakout": brk,
            "boosters": [
                {"id": b, "label": b, "value": None, "available": False, "reading": "基线积累中"}
                for b in BOOSTER_IDS
            ],
            "history": list(history),
        }
    )


def range_block(
    range_4h: RangeInfo | None = None,
    range_1h: RangeInfo | None = None,
    wave_info: WaveInfo | None = None,
) -> RangeBlock:
    """range 块；不给波段时自动补一个与 4H 破位一致的。"""
    four = range_4h if range_4h is not None else box()
    one = range_1h if range_1h is not None else box(start_ms=T0 - 20 * H, age_h=20.0)
    wav = wave_info if wave_info is not None else wave(brk=four.breakout)
    return RangeBlock(range_4h=four, range_1h=one, wave=wav, rule_version="structure-rules-v1")


# ---------------------------------------------------------------- 拐点
def pivot(
    kind: PivotKind,
    price: float,
    extreme_ms: int,
    confirmed_ms: int | None = None,
    swing_pct: float | None = 3.2,
    swing_atr: float | None = 4.1,
    context: PivotContext | None = None,
) -> PivotPoint:
    return PivotPoint.model_validate(
        {
            "kind": kind,
            "price": price,
            "extreme_ms": extreme_ms,
            "confirmed_ms": confirmed_ms if confirmed_ms is not None else extreme_ms + 8 * H,
            "swing_pct": swing_pct,
            "swing_atr": swing_atr,
            "context": context,
        }
    )


def pivots_block(**levels: Sequence[PivotPoint]) -> PivotsBlock:
    """pivots 块：`pivots_block(small=[...], large=[...])`，没给的级别为空。"""
    names: tuple[PivotLevelName, ...] = ("small", "mid", "large")
    return PivotsBlock.model_validate(
        {
            "levels": [
                {
                    "level": name,
                    "timeframe": _PIVOT_TF[name],
                    "unit_usd": 800.0,
                    "n": _PIVOT_N[name],
                    "confirmed": list(levels.get(name, ())),
                    "pending": None,
                }
                for name in names
            ],
            "suspected": {"available": False, "reason": "第 5 期"},
            "rule_version": "structure-rules-v1",
        }
    )
