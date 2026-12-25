"""波段 6 阶段与助推因子（P2 规格 3.3，自定基线，基于 4H 箱体）。签名在地基阶段定稿。

阶段判定（以 4H K 线的收盘时刻为钟，纯函数）：
1 forming：有箱体，箱龄 < 历史箱体持续时间中位数（历史样本不足 `range.duration_min_samples` 时
  一直算 forming）；2 mature：箱龄 ≥ 中位数；
3 breakout：破位后 0 – `wave.breakout_h` 小时；4 expansion：`breakout_h` – `expansion_h` 且未失败；
5 target：TP1 已命中，或已超过 `expansion_h`；6 failed：破位后收盘回到箱内（优先于 3 / 4 / 5）。
无箱体且不在破位后流程中 → null 阶段（文案取 `wave.idle`）。阶段 1–2 的 `dir` 为 0，3–6 为破位方向。

实现补充：
- 时间分界按收盘时刻的破位龄判：`< breakout_h` 为 3，`[breakout_h, expansion_h)` 为 4，
  `≥ expansion_h` 为 5（那一根收盘之后的每一刻都已超过阈值）。4H 上即破位后第 0 / 4 小时收盘
  为 3，第 8–20 小时收盘为 4，第 24 小时收盘起为 5。
- 破位后流程的起止以 `breakout_state.active` 为准：跟踪结束（新箱体成立或跟踪期满）即离开 3–6。
- 有箱体就按箱体判：开关 `breakout.track_with_new_box` 打开时旧破位可能还在跟踪，但阶段、箱体价位
  都只看新箱体（1 / 2），旧破位另由 `RangeInfo.prior_breakout` 展示，不影响波段。
- 阶段 5 的「TP1 已命中」跟随开关 `breakout.count_from_next_bar`：打开后，破位那根自己的影线越过
  TP1 不算命中，波段先走 3 / 4，等之后的 K 线真正到达才进 5。
- `ctx.boosters` 不足六个（回放、助推因子还没算出来）时，缺的补「不可用」占位，契约要求固定六个。
- 一次来了多根待处理的 K 线时，只在最后一根上判一次阶段（中间那几根的上游状态已无从得知）；
  要补多根请走 `market.calc.structure.advance`。
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence

from common.logging import get_logger
from contract import (
    BOOSTER_IDS,
    PHASE_CODES,
    Booster,
    Dir3,
    PhaseCode,
    PhaseDuration,
    WaveInfo,
    WavePhase,
    WaveRange,
    WaveSegment,
)
from market.calc import _wave_boosters
from market.calc._levels import breakout_levels
from market.calc._lookup import HOUR_MS, PCT
from market.calc._range_stats import first_pending, hours_between, median_duration_h
from market.calc.states import NO_CURSOR, WaveSeg, WaveState
from market.calc.types_p2 import BoosterInputs, WaveCtx
from market.domain_p2 import BarAgg
from market.rules.structure_model import StructureRules

__all__ = ["build_boosters", "init_state", "step"]

_log = get_logger(__name__)

Phase = tuple[PhaseCode, Dir3]


def init_state() -> WaveState:
    """空状态：`cursor_ms = NO_CURSOR`、无进行中的段、无历史。"""
    return WaveState(NO_CURSOR)


def _phase_at(ms: int, ctx: WaveCtx, rules: StructureRules) -> Phase | None:
    """`ms`（一根 4H K 线的收盘时刻）那一刻所处的阶段；null 阶段为 None。"""
    box = ctx.range_state.active
    if box is not None:
        median_h = median_duration_h(ctx.range_state.closed, rules.range.duration_min_samples)
        is_mature = median_h is not None and hours_between(box.start_ms, ms) >= median_h
        return ("mature" if is_mature else "forming", 0)
    track = ctx.breakout_state.active
    if track is None:
        return None
    if track.failed_ms is not None:
        return ("failed", track.dir)
    age_h = hours_between(track.brk_ms, ms)
    if track.tp1_hit_ms is not None or age_h >= rules.wave.expansion_h:
        return ("target", track.dir)
    return ("expansion" if age_h >= rules.wave.breakout_h else "breakout", track.dir)


def _advance(state: WaveState, bar: BarAgg, ctx: WaveCtx, rules: StructureRules) -> WaveState:
    """在 `bar` 收盘这一刻判阶段；变了就结束当前段、开新段。"""
    phase = _phase_at(bar.close_ms, ctx, rules)
    current = state.current
    held = None if current is None else (current.phase_code, current.dir)
    if phase == held:
        return WaveState(bar.open_ms, current, state.history)
    history = state.history
    if current is not None:
        done = WaveSeg(
            current.phase_code, current.dir, current.start_ms, current.start_px, bar.close_ms,
            bar.close,
        )  # fmt: skip
        history = (*history, done)[-rules.wave.history_max :]
    opened = None if phase is None else WaveSeg(phase[0], phase[1], bar.close_ms, bar.close)
    box, track = ctx.range_state.active, ctx.breakout_state.active
    _log.info(
        "wave_phase_changed",
        at_ms=bar.close_ms,
        close=bar.close,
        from_phase=None if held is None else held[0],
        to_phase=None if phase is None else phase[0],
        dir=0 if phase is None else phase[1],
        box_start_ms=None if box is None else box.start_ms,
        closed_boxes=len(ctx.range_state.closed),
        brk_ms=None if track is None else track.brk_ms,
        tp1_hit=None if track is None else track.tp1_hit_ms is not None,
        failed=None if track is None else track.failed_ms is not None,
    )
    return WaveState(bar.open_ms, opened, history)


def _wave_phase(seg: WaveSeg | None, rules: StructureRules) -> WavePhase:
    if seg is None:
        idle = rules.wave.idle
        return WavePhase(dir=0, phase=None, phase_code=None, phase_label=idle.label, tip=idle.tip)
    text = rules.wave.phases[seg.phase_code]
    return WavePhase(
        dir=seg.dir,
        phase=PHASE_CODES.index(seg.phase_code) + 1,
        phase_code=seg.phase_code,
        phase_label=text.label,
        tip=text.tip,
    )


def _phase_duration(state: WaveState, now_ms: int) -> PhaseDuration:
    current = state.current
    if current is None:
        return PhaseDuration(cur_h=None, median_h=None, n=0)
    past = [
        hours_between(seg.start_ms, seg.end_ms)
        for seg in state.history
        if seg.phase_code == current.phase_code and seg.end_ms is not None
    ]
    return PhaseDuration(
        cur_h=hours_between(current.start_ms, now_ms),
        median_h=statistics.median(past) if past else None,
        n=len(past),
    )


def _wave_range(ctx: WaveCtx, rules: StructureRules) -> WaveRange | None:
    """波段所依据的箱体：进行中的 → 破位后流程里被破位的 → 最近结束的；都没有为 None。"""
    box, track = ctx.range_state.active, ctx.breakout_state.active
    if box is not None:
        high, low = box.high, box.low
    elif track is not None:
        high, low = track.high, track.low
    elif ctx.range_state.closed:
        high, low = ctx.range_state.closed[-1].high, ctx.range_state.closed[-1].low
    else:
        return None
    return WaveRange(
        lo=low,
        mid=(high + low) / 2,
        hi=high,
        brk_up_px=breakout_levels(high, low, 1, rules.breakout).brk_px,
        brk_dn_px=breakout_levels(high, low, -1, rules.breakout).brk_px,
    )


def _segments(history: Sequence[WaveSeg]) -> tuple[WaveSegment, ...]:
    return tuple(
        WaveSegment(
            phase_code=seg.phase_code,
            dir=seg.dir,
            start_ms=seg.start_ms,
            end_ms=seg.end_ms,
            change_pct=(seg.end_px / seg.start_px - 1) * PCT,
            duration_h=(seg.end_ms - seg.start_ms) / HOUR_MS,
        )
        for seg in history
        if seg.end_ms is not None and seg.end_px is not None
    )


def _six_boosters(given: Sequence[Booster], rules: StructureRules) -> tuple[Booster, ...]:
    """固定六个、按 `BOOSTER_IDS` 排序；`given` 里有的原样用，缺的补不可用占位。"""
    by_id = {booster.id: booster for booster in given}
    return tuple(
        by_id.get(booster_id) or _wave_boosters.placeholder(booster_id, rules.wave.boosters)
        for booster_id in BOOSTER_IDS
    )


def _view(state: WaveState, ctx: WaveCtx, rules: StructureRules) -> WaveInfo:
    return WaveInfo(
        wave=_wave_phase(state.current, rules),
        phase_duration=_phase_duration(state, ctx.now_ms),
        range=_wave_range(ctx, rules),
        breakout=ctx.breakout,
        boosters=_six_boosters(ctx.boosters, rules),
        history=_segments(state.history),
    )


def step(
    state: WaveState, bars: Sequence[BarAgg], ctx: WaveCtx, rules: StructureRules
) -> tuple[WaveState, WaveInfo]:
    """处理新收盘的 4H K 线并给出波段视图。

    **一次只保证正确处理一根新 K 线**（`ctx` 里的两个上游状态必须处理到 `bars` 的最后一根）；
    多根一起补时由 `market.calc.structure.advance` 逐根驱动。

    阶段变化时：结束 `state.current`（`end_ms` / `end_px` 取这根 K 线的收盘时刻与收盘价）并追加到
    `history`（最多 `wave.history_max` 段），再开新段；进入 null 阶段则 `current = None`。

    Returns:
        `(新状态, WaveInfo)`：
        - `wave`：当前阶段，文案取 `rules.wave.phases[code]`（null 阶段取 `rules.wave.idle`）；
        - `phase_duration`：`cur_h = (ctx.now_ms − current.start_ms)` 小时；`median_h` / `n` 由
          `history` 里同一 `phase_code` 的段统计；
        - `range`：进行中的箱体，或破位后流程里被破位的那个箱体；都没有时取最近结束的箱体，
          从未有过箱体为 None；
        - `breakout` / `boosters`：原样取自 `ctx`；
        - `history`：契约 `WaveSegment`（`change_pct = (end_px ÷ start_px − 1) × 100`）。
    """
    if first_pending(bars, state.cursor_ms) < len(bars):
        state = _advance(state, bars[-1], ctx, rules)
    return state, _view(state, ctx, rules)


def build_boosters(
    inputs: BoosterInputs, now_ms: int, rules: StructureRules
) -> tuple[Booster, ...]:
    """六个助推因子，顺序同 `contract.BOOSTER_IDS`（纯函数；只用 `now_ms` 之前已收盘的条）。

    - `F_zperp_24h` / `F_zperp_7d`：最近 24h / 7d 永续主动净买量，相对近 `base_days` 天里
      同长度滚动窗口的 z 值；
    - `F_spot_perp24`：现货 24h 的 z − 永续 24h 的 z；
    - `O_dvol_pct`：最新 DVOL 在近 `dvol_days` 天历史里的分位（0–100）；
    - `V_mkt24h`：`volume_venues` 合成的近 24h 成交量 ÷ 近 `base_days` 天的日均值；
    - `E_btc_qqq`：恒为 `available=false`，原因取 `boosters.unavailable`。

    基线不足（少于 `min_base_days` 天、DVOL 点数少于 `dvol_min_points`、缺买卖量）的因子
    `available=false`、`value=None`、`reading` 取 `boosters.accumulating`；
    标签取 `boosters.labels`。
    """
    return _wave_boosters.build(inputs, now_ms, rules)
