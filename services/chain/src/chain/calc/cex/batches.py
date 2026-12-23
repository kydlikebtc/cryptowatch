"""估算批次与状态机（规格 6.2 / 6.3）。只在 1H 收盘时推进。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from itertools import pairwise

from chain.calc.cex._ledger import (
    advance_atr,
    baseline_threshold,
    in_window,
    reduce_side,
    refresh_net_oi,
    register,
)
from chain.calc.cex._status import (
    HOUR_MS,
    TERMINAL,
    classify,
    cleared_reason,
    closing_side,
    position_of,
    recent_reduced,
)
from chain.calc.cex._view import batches_view
from chain.calc.cex.types import Batch, BatchState, CexHour, HourDelta
from chain.rules import CexRules
from common.logging import get_logger
from contract import CexVenue, CostBand, VenueBatches

__all__ = ["initial_batch_state", "step_batches", "venue_batches"]

_log = get_logger(__name__)


def initial_batch_state(venue: CexVenue, rules: CexRules) -> BatchState:
    """空状态，`cursor_ms = 0`。"""
    return BatchState(
        venue=venue, rule_version=rules.rule_version, cursor_ms=0, last_close=None, atr=None,
        atr_seed=(), deltas=(), lots=(), batches=(),
    )  # fmt: skip


def step_batches(state: BatchState, hours: Sequence[CexHour], rules: CexRules) -> BatchState:
    """按时间顺序处理已收盘的小时；早于 `state.cursor_ms` 的跳过，所以可以安全地重复投喂。

    每个小时依次：更新 ATR 与基线窗口 → ΔOI < 0 时冲减在场 lot → ΔOI > 0 时登记 lot、达到门槛的
    并入或新建批次 → 重判每个批次的状态 → 清掉过期的 lot 与过了展示期的批次。

    - 判定只用到该小时为止的数据：把输入截断到 T 回放，得到的批次与状态是全量回放里不晚于 T 部分
      的前缀（验收项）。
    - 基线用**该小时之前**的窗口，不含它自己。
    - 小时之间有缺口时照常处理下一个；缺 ΔOI 的小时不参与基线、不登记、不冲减，只重判状态；
      缺买卖量的减仓小时按剩余量分摊给两侧（`reduce_side`）。
    - 每次批次创建 / 合并 / 状态迁移记一条日志，带输入数值。

    Args:
        hours: `aggregate_hours` 的结果，升序，须为同一场所。

    Raises:
        ValueError: 场所与状态不一致，或小时不是严格升序。
    """
    if any(hour.venue != state.venue for hour in hours):
        raise ValueError(f"小时的场所与状态 {state.venue} 不一致")
    if any(later.open_ms <= earlier.open_ms for earlier, later in pairwise(hours)):
        raise ValueError("hours 必须按 open_ms 严格升序")
    for hour in hours:
        if hour.open_ms >= state.cursor_ms:
            state = _advance(state, hour, rules)
    return state


def venue_batches(
    state: BatchState,
    price: float | None,
    *,
    hl_cost_bands: Sequence[CostBand] | None,
    peers: Mapping[CexVenue, BatchState],
    rules: CexRules,
) -> VenueBatches:
    """一所的对外批次。

    有效小时数少于 `baseline.min_hours` 时 `state="warming"`、`items` 为空、`lots` 为 null。
    `items` 按 `size_btc` 降序取前 `display.max_items` 个，不列 expired。

    Args:
        price: 现价；None 时 `pnl_pct` 与两个 `*_in_profit_pct` 为 null。
        hl_cost_bands: 判共振用；None（HL 不可用）时 `hl_resonance` 为 null；方向不明的同样为 null。
        peers: 其他场所的状态；同一小时有别的场所出现同向批次即 `cross_venue`。
    """
    return batches_view(state, price, hl_cost_bands=hl_cost_bands, peers=peers, rules=rules)


def _advance(state: BatchState, hour: CexHour, rules: CexRules) -> BatchState:
    """处理一个小时，返回新状态。"""
    close_ms = hour.open_ms + HOUR_MS
    window_ms = rules.baseline.window_days * 24 * HOUR_MS
    prior = in_window(state.deltas, hour.open_ms, window_ms)
    atr, seed = advance_atr(state, hour, rules.hours.atr_period)
    moved = refresh_net_oi(replace(state, atr=atr, atr_seed=seed), hour)
    moved = reduce_side(moved, hour, closing_side(hour), rules)
    moved = register(moved, hour, baseline_threshold(prior, rules), rules)
    deltas = _with_delta(prior, hour)
    lot_since_ms = close_ms - rules.lots.window_h * HOUR_MS
    show_ms = rules.status.cleared_show_h * HOUR_MS
    signal_since_ms = close_ms - rules.status.expire_h * HOUR_MS - show_ms
    batches = tuple(_restate(batch, moved, hour, rules) for batch in moved.batches)
    return replace(
        moved,
        cursor_ms=close_ms,
        last_close=hour.close,
        deltas=in_window(deltas, close_ms, window_ms),
        lots=tuple(
            lot for lot in moved.lots if lot.open_ms >= lot_since_ms and lot.remaining_base > 0
        ),
        batches=tuple(
            batch
            for batch in batches
            if batch.status not in TERMINAL or close_ms - batch.status_since_ms < show_ms
        ),
        signals=tuple(signal for signal in moved.signals if signal.open_ms >= signal_since_ms),
    )


def _with_delta(deltas: tuple[HourDelta, ...], hour: CexHour) -> tuple[HourDelta, ...]:
    """把该小时并进基线窗口；缺 ΔOI 的小时不参与。"""
    if hour.d_oi is None or hour.oi_end is None:
        return deltas
    return (*deltas, HourDelta(hour.open_ms, hour.d_oi, hour.oi_end))


def _restate(batch: Batch, state: BatchState, hour: CexHour, rules: CexRules) -> Batch:
    """按当前小时重判一个批次的状态；终态不再变。"""
    if batch.status in TERMINAL:
        return batch
    close_ms = hour.open_ms + HOUR_MS
    where = position_of(batch, hour.close, state.atr, rules)
    red = recent_reduced(batch, hour.open_ms, rules)
    status = classify(batch, close_ms=close_ms, where=where, red=red, rules=rules)
    if status == batch.status:
        return batch
    reason = cleared_reason(batch) if status == "cleared" else None
    _log.info(
        "cex_batch_status", venue=state.venue, side=batch.side, first_ms=batch.first_ms,
        hour_ms=hour.open_ms, previous=batch.status, status=status, where=where,
        retained=round(batch.remaining_base / batch.size_base, 4), red=round(red, 4),
        close=hour.close, cost_lo=batch.cost.lo, cost_hi=batch.cost.hi, atr=state.atr,
        cleared_reason=reason,
    )  # fmt: skip
    return replace(batch, status=status, status_since_ms=close_ms, cleared_reason=reason)
