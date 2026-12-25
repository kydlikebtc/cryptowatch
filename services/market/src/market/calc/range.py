"""动态箱体计算器（P2 规格 3.1，自定基线）。签名在地基阶段定稿，实现方只填函数体。

纯函数：不碰时钟（时刻取 `ctx.now_ms`）、网络、库，不改入参；只用已收盘 K 线，任何时刻的输出
只依赖该时刻之前已收盘的数据。阈值全部取自 `StructureRules`。

识别规则（对某个周期）：
- 候选：最近连续 `min_bars` 根已收盘 K 线的收盘价全部落在 [lo, hi]（hi / lo 为这些 K 线的最高 /
  最低），且 `min_width_atr × ATR14 ≤ hi − lo ≤ max_width_atr × ATR14`（ATR 取第 `min_bars` 根
  处的值，尚无 ATR 时不成立）。候选窗口不得包含上一个箱体的 K 线（含破位那根）。
- 延续：新 K 线收盘仍在 [lo − tol, hi + tol]（tol = `tol_w` × 箱宽）内则箱体延续，边沿不外扩
  （影线刺穿不改边沿）。
- 结束：收盘价越过破位确认位（边沿 ± tol）→ 破位：`active` 转成 `ClosedBox` 追加到 `closed`。

实现补充：
- 「连续」按时间判断：窗口里的 `min_bars` 根必须首尾相接（中间缺了桶就不算），缺口之后要重新
  凑满 `min_bars` 根才可能成立；进行中的箱体遇到缺口不结束，照常处理之后现存的 K 线。
- 收盘价恰好落在确认位上仍算延续，越过才算破位。
- 正常的 K 线收盘价必然在自己的高低之间，所以候选条件实际只剩宽度约束；收盘价检查留着是为了
  挡住高低收不自洽的坏数据。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Literal

from common.logging import get_logger
from contract import DevState, PrevRange, RangeInfo, RangeTimeframe, VpLevels
from market.calc._bars import atr_init, atr_step
from market.calc._lookup import PCT
from market.calc._range_stats import duration_stats, first_pending, hours_between
from market.calc.states import NO_CURSOR, Box, ClosedBox, RangeState
from market.calc.types_p2 import RangeCtx
from market.domain_p2 import TIMEFRAME_MS, BarAgg
from market.rules.structure_model import RangeTfRules, StructureRules

__all__ = ["attach_profile", "init_state", "rebuild", "step", "to_prev_range"]

_log = get_logger(__name__)


def init_state(timeframe: RangeTimeframe, rules: StructureRules) -> RangeState:
    """某周期的空状态：`cursor_ms = NO_CURSOR`、ATR 周期取 `rules.atr_period`、无箱体无历史。"""
    return RangeState(timeframe, NO_CURSOR, atr_init(rules.atr_period))


def _candidate(
    bars: Sequence[BarAgg],
    index: int,
    atr: float | None,
    state: RangeState,
    tf_rules: RangeTfRules,
) -> Box | None:
    """以 `bars[index]` 收尾的 `min_bars` 根窗口能否成箱；能则返回新箱体。"""
    first_index = index - tf_rules.min_bars + 1
    if atr is None or atr <= 0 or first_index < 0:
        return None
    window = bars[first_index : index + 1]
    first, last = window[0], window[-1]
    if state.closed and first.open_ms <= state.closed[-1].break_open_ms:
        return None  # 窗口还压着上一个箱体（含破位那根）
    if last.open_ms - first.open_ms != (tf_rules.min_bars - 1) * TIMEFRAME_MS[state.timeframe]:
        return None  # 窗口内有缺口，不算连续
    high = max(bar.high for bar in window)
    low = min(bar.low for bar in window)
    width = high - low
    if not tf_rules.min_width_atr * atr <= width <= tf_rules.max_width_atr * atr:
        return None
    if any(not low <= bar.close <= high for bar in window):
        return None
    if _one_way(first, last, width, tf_rules.max_drift_ratio):
        _log.debug(
            "range_candidate_one_way",
            timeframe=state.timeframe,
            start_ms=first.open_ms,
            drift=abs(last.close - first.open),
            width=width,
            max_drift_ratio=tf_rules.max_drift_ratio,
        )
        return None
    return Box(first.open_ms, last.close_ms, high, low, atr)


def _one_way(first: BarAgg, last: BarAgg, width: float, limit: float | None) -> bool:
    """窗口是不是一段单边走势：净位移占高低差的比例超过 `limit`（规则没设上限时恒为否）。

    规格 3.1 的候选条件只约束宽度（「收盘价都在窗口高低点之内」恒成立），一段单边行情也会成箱
    （评审 L-05）。这是可选的排除项，默认关闭；是否启用、取多大属于基线，需要人确认。
    """
    if limit is None or width <= 0:
        return False
    return abs(last.close - first.open) / width > limit


def _exit_dir(box: Box, close: float, tol_w: float) -> Literal[1, -1] | None:
    """收盘价越过哪一侧的破位确认位；仍在容差带内为 None。"""
    tol = tol_w * box.width
    if close > box.high + tol:
        return 1
    if close < box.low - tol:
        return -1
    return None


def _close_box(box: Box, bar: BarAgg, exit_dir: Literal[1, -1]) -> ClosedBox:
    return ClosedBox(
        start_ms=box.start_ms,
        formed_ms=box.formed_ms,
        end_ms=bar.close_ms,
        high=box.high,
        low=box.low,
        atr=box.atr,
        exit_dir=exit_dir,
        break_open_ms=bar.open_ms,
        break_close=bar.close,
        break_vol=bar.vol_base,
    )


def _advance(
    state: RangeState, bars: Sequence[BarAgg], index: int, rules: StructureRules
) -> RangeState:
    """处理 `bars[index]` 这一根：只看它和它之前的条。"""
    bar = bars[index]
    atr = atr_step(state.atr, bar)
    base = replace(state, cursor_ms=bar.open_ms, atr=atr, last_close=bar.close)
    box = state.active
    if box is None:
        tf_rules = rules.range.timeframes[state.timeframe]
        formed = _candidate(bars, index, atr.value, state, tf_rules)
        if formed is None:
            return base
        _log.info(
            "range_formed", timeframe=state.timeframe, start_ms=formed.start_ms,
            formed_ms=formed.formed_ms, high=formed.high, low=formed.low, atr=formed.atr,
            width_atr=formed.width / formed.atr, min_bars=tf_rules.min_bars,
        )  # fmt: skip
        return replace(base, active=formed)
    exit_dir = _exit_dir(box, bar.close, rules.range.tol_w)
    if exit_dir is None:
        return base
    closed = _close_box(box, bar, exit_dir)
    _log.info(
        "range_broken", timeframe=state.timeframe, start_ms=box.start_ms, end_ms=closed.end_ms,
        high=box.high, low=box.low, close=bar.close, exit_dir=exit_dir,
        duration_h=closed.duration_h, tol_w=rules.range.tol_w,
    )  # fmt: skip
    history = (*state.closed, closed)[-rules.range.history_max :]
    return replace(base, active=None, closed=history)


def to_prev_range(box: ClosedBox) -> PrevRange:
    """把一个已被破位的箱体换成契约 `PrevRange`。"""
    return PrevRange(
        start_ms=box.start_ms,
        end_ms=box.end_ms,
        high=box.high,
        low=box.low,
        mid=(box.high + box.low) / 2,
        width_usd=box.width,
        duration_h=box.duration_h,
        exit_dir=box.exit_dir,
    )


def _outside(price: float | None, high: float, low: float) -> DevState | None:
    if price is None:
        return None
    if price > high:
        return "outside_high"
    return "outside_low" if price < low else None


def _view(state: RangeState, ctx: RangeCtx, rules: StructureRules) -> RangeInfo:
    box = state.active
    prev = state.closed[-1] if state.closed else None
    cur_h = None if box is None else hours_between(box.start_ms, ctx.now_ms)
    stats = duration_stats(state.closed, cur_h, rules.range)
    prev_range = None if prev is None else to_prev_range(prev)
    if box is None:
        return RangeInfo(
            in_range=False, start_ms=None, age_h=None,
            wait_h=None if prev is None else hours_between(prev.end_ms, ctx.now_ms),
            width_usd=None, width_atr=None, high=None, low=None, mid=None, poc=None, vah=None,
            val=None, pos_range_pct=None, dev_state=None, prev_range=prev_range,
            duration_stats=stats, breakout=None,
        )  # fmt: skip
    return RangeInfo(
        in_range=True,
        start_ms=box.start_ms,
        age_h=cur_h,
        wait_h=None,
        width_usd=box.width,
        width_atr=box.width / box.atr,
        high=box.high,
        low=box.low,
        mid=box.mid,
        poc=None,
        vah=None,
        val=None,
        pos_range_pct=None if ctx.price is None else (ctx.price - box.low) / box.width * PCT,
        dev_state=_outside(ctx.price, box.high, box.low),
        prev_range=prev_range,
        duration_stats=stats,
        breakout=None,
    )


def step(
    state: RangeState, bars: Sequence[BarAgg], ctx: RangeCtx, rules: StructureRules
) -> tuple[RangeState, RangeInfo]:
    """处理新收盘的 K 线并给出当前箱体视图。

    Args:
        state: 上一状态（不被修改）。
        bars: 该周期主场所**全部可用**的已收盘聚合条，升序、可有缺口；只处理
            `open_ms > state.cursor_ms` 的条，更早的条只用来回看候选窗口。传入的条数不少于
            `min_bars` 即可，传全量也行（结果相同）。
        ctx: 当前时刻与现价。
        rules: 结构规则；本周期的阈值在 `rules.range.timeframes[state.timeframe]`。

    Returns:
        `(新状态, RangeInfo)`。`RangeInfo` 里 `poc / vah / val` 恒为 None、`breakout` 恒为 None
        ——前者由 `attach_profile` 补，后者由调用方用 `breakout.step` 的输出补（见
        `market.calc.structure`）。`dev_state` 在这里只判 outside_high / outside_low，其余为 None。
        `duration_stats` 由 `state.closed` 统计（`n < duration_min_samples` 时 verdict 为 None）；
        无箱体时 `prev_range = closed[-1]`、`wait_h = (ctx.now_ms − prev.end_ms)` 小时。
        没有新 K 线时状态原样返回，只按 `ctx` 刷新视图。
    """
    for index in range(first_pending(bars, state.cursor_ms), len(bars)):
        state = _advance(state, bars, index, rules)
    return state, _view(state, ctx, rules)


def rebuild(
    timeframe: RangeTimeframe, bars: Sequence[BarAgg], ctx: RangeCtx, rules: StructureRules
) -> tuple[RangeState, RangeInfo]:
    """从零重建：`step(init_state(timeframe, rules), bars, ctx, rules)`。"""
    return step(init_state(timeframe, rules), bars, ctx, rules)


def _value_area_state(price: float, levels: VpLevels) -> DevState:
    if price > levels.vah:
        return "above_vah"
    return "below_val" if price < levels.val else "inside"


def attach_profile(info: RangeInfo, levels: VpLevels | None, price: float | None) -> RangeInfo:
    """把箱内成交量分布（`vp.vp_levels` 对箱体起点以来的 1m 条的输出）填进 `RangeInfo`。

    填 `poc / vah / val`，并据此把箱内的 `dev_state` 细分为 above_vah / inside / below_val
    （`step` 已判为 outside_* 的保持不变）。`info.in_range` 为 False、`levels` 或 `price` 为 None
    时原样返回 `info`。返回新对象，不改入参。
    """
    high, low = info.high, info.low
    if not info.in_range or levels is None or price is None or high is None or low is None:
        return info
    dev_state = info.dev_state or _outside(price, high, low) or _value_area_state(price, levels)
    return info.model_copy(
        update={"poc": levels.poc, "vah": levels.vah, "val": levels.val, "dev_state": dev_state}
    )
