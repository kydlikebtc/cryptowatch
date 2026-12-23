"""破位与目标位跟踪（P2 规格 3.2，系数已验证）。签名在地基阶段定稿，实现方只填函数体。

纯函数、只用已收盘 K 线。每个周期一份状态，紧跟在同周期的 `range.step` 之后调用：
- 开始：`ctx.range_state.closed[-1]` 的破位 K 线就是本次处理的最后一根（`break_open_ms` 等于它的
  `open_ms`）→ 新建 `BreakoutTrack`：位置用 `_levels.breakout_levels`，`vol_rel` = 破位那根成交量 ÷
  `_bars.avg_volume(bars, before_ms=破位那根 open_ms, window_ms=vol_base_days 天,
  min_bars=vol_min_bars[周期])`，分档用 `_levels.vol_tag`。已有进行中的跟踪则先结束它。
- 更新（之后每根）：`extreme_px` 取顺向极值；影线触及 `tp1` / `tp2` 记命中时刻；
  收盘回到 [low, high] 记 `failed_ms`（只记第一次）。
- 结束：`ctx.range_state.active` 出现新箱体，或距 `brk_ms` 超过 `breakout.track_h` 小时 →
  记 `ended_ms`，移入 `past`。

实现补充：
- 破位那根自己也参与延伸与命中判定（一根大阳线可以在破位的同时摸到 TP1）。
- 失败按「收盘回到被破的边沿以内」判：向上破位后收盘 ≤ 上沿、向下破位后收盘 ≥ 下沿。
  一根 K 线直接穿过整个箱体收到另一侧，同样是失败。失败之后照常跟踪延伸与命中。
- 跟踪期以 K 线收盘为钟：收盘时刻距 `brk_ms` 满 `track_h` 小时的那一根是最后一根被计入的，
  随即结束；隔了缺口、收盘时刻已超出跟踪期的 K 线不计入，只用来结束跟踪。
- 新箱体成立的那一根先计入、再结束（它仍在破位后的行情里）。
- 破位与成箱的时刻都能从 `range_state`（`closed` 的 `break_open_ms` / `formed_ms` 与 `active`）
  查到，所以一次补多根时只要这些箱体还在 `range_state.closed` 里，结果与逐根调用相同。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Final

from common.logging import get_logger
from contract import Breakout, RangeTimeframe
from market.calc._bars import avg_volume
from market.calc._levels import breakout_levels, vol_tag
from market.calc._lookup import HOUR_MS
from market.calc._range_stats import first_pending, hours_between
from market.calc.states import NO_CURSOR, BreakoutState, BreakoutTrack, ClosedBox, RangeState
from market.calc.types_p2 import BreakoutCtx
from market.domain_p2 import BarAgg
from market.rules.structure_model import StructureRules

__all__ = ["init_state", "step", "to_contract"]

_log = get_logger(__name__)

_DAY_MS: Final = 24 * HOUR_MS


@dataclass(frozen=True, slots=True)
class _BoxEvents:
    """从箱体状态里读出的两类时刻。

    Attributes:
        breaks: 破位那根 K 线的开盘时刻 → 被破位的箱体。
        formed: 各箱体（已结束的与进行中的）的成立时刻，升序。
    """

    breaks: Mapping[int, ClosedBox]
    formed: tuple[int, ...]


def init_state(timeframe: RangeTimeframe) -> BreakoutState:
    """某周期的空状态：`cursor_ms = NO_CURSOR`、无进行中的跟踪、无历史。"""
    return BreakoutState(timeframe, NO_CURSOR)


def _box_events(range_state: RangeState) -> _BoxEvents:
    formed = [box.formed_ms for box in range_state.closed]
    if range_state.active is not None:
        formed.append(range_state.active.formed_ms)
    return _BoxEvents(
        breaks={box.break_open_ms: box for box in range_state.closed},
        formed=tuple(sorted(formed)),
    )


def _hit(track: BreakoutTrack, bar: BarAgg, target: float) -> bool:
    return bar.high >= target if track.dir == 1 else bar.low <= target


def _is_back_inside(track: BreakoutTrack, close: float) -> bool:
    return close <= track.high if track.dir == 1 else close >= track.low


def _observe(track: BreakoutTrack, bar: BarAgg) -> BreakoutTrack:
    """把一根 K 线计入跟踪：顺向极值、目标位命中、失败（各只记第一次）。"""
    extreme = max(track.extreme_px, bar.high) if track.dir == 1 else min(track.extreme_px, bar.low)
    tp1_hit_ms, tp2_hit_ms, failed_ms = track.tp1_hit_ms, track.tp2_hit_ms, track.failed_ms
    if tp1_hit_ms is None and _hit(track, bar, track.tp1):
        tp1_hit_ms = bar.close_ms
        _log.info("breakout_target_hit", timeframe=track.timeframe, target="tp1", px=track.tp1,
                  dir=track.dir, brk_ms=track.brk_ms, hit_ms=bar.close_ms)  # fmt: skip
    if tp2_hit_ms is None and _hit(track, bar, track.tp2):
        tp2_hit_ms = bar.close_ms
        _log.info("breakout_target_hit", timeframe=track.timeframe, target="tp2", px=track.tp2,
                  dir=track.dir, brk_ms=track.brk_ms, hit_ms=bar.close_ms)  # fmt: skip
    if failed_ms is None and _is_back_inside(track, bar.close):
        failed_ms = bar.close_ms
        _log.info("breakout_failed", timeframe=track.timeframe, dir=track.dir, close=bar.close,
                  high=track.high, low=track.low, brk_ms=track.brk_ms,
                  failed_ms=bar.close_ms)  # fmt: skip
    return replace(
        track, extreme_px=extreme, tp1_hit_ms=tp1_hit_ms, tp2_hit_ms=tp2_hit_ms,
        failed_ms=failed_ms,
    )  # fmt: skip


def _open_track(
    box: ClosedBox, bars: Sequence[BarAgg], bar: BarAgg, timeframe: RangeTimeframe,
    rules: StructureRules,
) -> BreakoutTrack:  # fmt: skip
    """由刚被破位的箱体与破位那根 K 线新建跟踪。"""
    brk = rules.breakout
    levels = breakout_levels(box.high, box.low, box.exit_dir, brk)
    base = avg_volume(
        bars,
        before_ms=bar.open_ms,
        window_ms=round(brk.vol_base_days * _DAY_MS),
        min_bars=brk.vol_min_bars[timeframe],
    )
    vol_rel = None if base is None or base <= 0 else box.break_vol / base
    track = BreakoutTrack(
        timeframe=timeframe, box_start_ms=box.start_ms, high=box.high, low=box.low,
        dir=box.exit_dir, brk_px=levels.brk_px, tp1=levels.tp1, tp2=levels.tp2,
        brk_ms=box.end_ms, break_close=box.break_close, vol_rel=vol_rel,
        vol_tag=vol_tag(vol_rel, brk), extreme_px=bar.high if box.exit_dir == 1 else bar.low,
    )  # fmt: skip
    _log.info(
        "breakout_started", timeframe=timeframe, dir=track.dir, high=box.high, low=box.low,
        brk_px=track.brk_px, tp1=track.tp1, tp2=track.tp2, brk_ms=track.brk_ms,
        break_close=box.break_close, break_vol=box.break_vol, vol_base=base, vol_rel=vol_rel,
        vol_tag=track.vol_tag,
    )  # fmt: skip
    return _observe(track, bar)


def _end(track: BreakoutTrack, ended_ms: int, reason: str) -> BreakoutTrack:
    _log.info("breakout_ended", timeframe=track.timeframe, dir=track.dir, brk_ms=track.brk_ms,
              ended_ms=ended_ms, reason=reason, tp1_hit=track.tp1_hit_ms is not None,
              tp2_hit=track.tp2_hit_ms is not None, failed=track.failed_ms is not None)  # fmt: skip
    return replace(track, ended_ms=ended_ms)


def _end_reason(track: BreakoutTrack, bar: BarAgg, events: _BoxEvents, track_ms: int) -> str | None:
    """这一根收盘后跟踪是否该结束；该结束则给出原因。"""
    if any(track.brk_ms < formed_ms <= bar.close_ms for formed_ms in events.formed):
        return "new_box"
    if bar.close_ms - track.brk_ms >= track_ms:
        return "window_over"
    return None


def _advance(
    state: BreakoutState, bars: Sequence[BarAgg], index: int, events: _BoxEvents,
    rules: StructureRules,
) -> BreakoutState:  # fmt: skip
    """处理 `bars[index]` 这一根。"""
    bar = bars[index]
    active, past = state.active, state.past
    track_ms = round(rules.breakout.track_h * HOUR_MS)
    box = events.breaks.get(bar.open_ms)
    if box is not None:
        if active is not None:
            past = (*past, _end(active, bar.close_ms, "new_break"))
        active = _open_track(box, bars, bar, state.timeframe, rules)
    elif active is not None:
        if bar.close_ms - active.brk_ms <= track_ms:
            active = _observe(active, bar)
        reason = _end_reason(active, bar, events, track_ms)
        if reason is not None:
            past = (*past, _end(active, bar.close_ms, reason))
            active = None
    return BreakoutState(state.timeframe, bar.open_ms, active, past[-rules.breakout.history_max :])


def step(
    state: BreakoutState, bars: Sequence[BarAgg], ctx: BreakoutCtx, rules: StructureRules
) -> tuple[BreakoutState, Breakout | None]:
    """处理新收盘的 K 线并给出当前破位的契约视图。

    **一次只保证正确处理一根新 K 线**：`ctx.range_state` 必须是同周期、处理到 `bars` 最后一根的
    箱体状态。多根一起补（重建、回放）时由 `market.calc.structure.advance` 逐根驱动。

    Args:
        state: 上一状态（不被修改）。
        bars: 该周期全部可用的已收盘聚合条，升序；只处理 `open_ms > state.cursor_ms` 的条，
            更早的条只用来算成交量基线。
        ctx: 当前时刻与同周期的箱体状态。
        rules: 结构规则（`rules.breakout`）。

    Returns:
        `(新状态, 当前破位)`；不在破位后流程中时第二项为 None。
    """
    first = first_pending(bars, state.cursor_ms)
    if first < len(bars):
        events = _box_events(ctx.range_state)
        for index in range(first, len(bars)):
            state = _advance(state, bars, index, events, rules)
    view = None if state.active is None else to_contract(state.active, ctx.now_ms, rules)
    return state, view


def to_contract(track: BreakoutTrack, now_ms: int, rules: StructureRules) -> Breakout:
    """把跟踪记录换成契约 `Breakout`。

    `age_h = (now_ms − brk_ms)` 小时；`in_golden_window` = `golden_from_h ≤ age_h ≤ golden_to_h`；
    `ext_w = |extreme_px − 被破的边沿| ÷ 箱宽`（不小于 0）；
    `tp*_hit` / `failed` 看对应时刻是否为 None。
    """
    age_h = hours_between(track.brk_ms, now_ms)
    edge = track.high if track.dir == 1 else track.low
    reach = track.dir * (track.extreme_px - edge)
    return Breakout(
        dir=track.dir,
        brk_px=track.brk_px,
        brk_ms=track.brk_ms,
        tp1=track.tp1,
        tp2=track.tp2,
        vol_rel=track.vol_rel,
        vol_tag=track.vol_tag,
        age_h=age_h,
        in_golden_window=rules.breakout.golden_from_h <= age_h <= rules.breakout.golden_to_h,
        ext_w=max(reach, 0.0) / (track.high - track.low),
        tp1_hit=track.tp1_hit_ms is not None,
        tp2_hit=track.tp2_hit_ms is not None,
        failed=track.failed_ms is not None,
    )
