"""三级已确认拐点（P2 规格 3.4）：ZigZag，波动单位 = 该周期 ATR14。签名在地基阶段定稿。

小 / 中 / 大三级分别跑在 4H / 1D / 1W（`rules.pivots.levels`），各一份状态。纯函数、只用已收盘
K 线：价格从未确认极值回撤 ≥ `n_atr` × ATR14（按**收盘价**量回撤，ATR 取触发那根处的值）即确认，
确认时刻 = 触发那根 K 线的收盘时刻；确认后不再改写。确认的同时换到反方向的新腿。

实现细节（逐根转移在 `_zigzag`）：
- 候选极值取 K 线的最高 / 最低；严格更高 / 更低才刷新，持平保留更早那根。
- 换腿时新腿的候选极值只取**严格晚于已确认极值那根**的价格：极值根之后到触发根（含）各根里
  最极端的一根——相邻两枚拐点之间不漏掉更极端的影线。触发根就是极值根时（单根振幅 ≥ N × ATR），
  K 线内高低先后未知，新腿从这根的**收盘价**起算，不用它的反向影线。回看用的是传进来的 `bars`，
  所以要把该周期全部可用的条都传进来（窗口够不到极值根时用够得到的部分并记 warning）。
- 同一根 K 线至多确认一个拐点：新腿自己的回撤要等下一根再量。
- 尚未定向（`leg = 0`）时状态里没有候选极值，高低两头的极值从 `bars` 里回看（所以要把该周期
  全部可用的条都传进来）。先被收盘价反向走出阈值的那一头成为第一个拐点；两头同时满足取时间更近的。
  极值落在序列第一根上时左侧没有数据，只定向、不记拐点——不拿数据起点冒充拐点。
- ATR 还没算出来（K 线不足 `atr_period + 1` 根）或为 0 时不确认，`unit_usd` / `pending` 为 None。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import cast

from common.logging import get_logger
from contract import (
    PIVOT_LEVELS,
    PendingPivot,
    PivotLevel,
    PivotLevelName,
    PivotPoint,
    PivotsBlock,
    Suspected,
)
from market.calc import _zigzag
from market.calc._bars import atr_init, pending_bars
from market.calc._barwin import check_series
from market.calc.states import NO_CURSOR, ZigzagState
from market.domain_p2 import BarAgg
from market.rules.structure_model import PivotLevelRules, StructureRules

__all__ = ["build_pivots_block", "init_state", "rebuild", "step"]

_log = get_logger(__name__)


def _level_rules(level: str, rules: StructureRules) -> PivotLevelRules:
    found = rules.pivots.levels.get(cast("PivotLevelName", level))
    if found is None:
        raise ValueError(f"未知的拐点级别: {level}（规则里有 {sorted(rules.pivots.levels)}）")
    return found


def init_state(level: PivotLevelName, rules: StructureRules) -> ZigzagState:
    """某一级的空状态：周期取 `rules.pivots.levels[level].timeframe`，ATR 周期取 `atr_period`。

    Raises:
        ValueError: 规则里没有这一级。
    """
    level_rules = _level_rules(level, rules)
    return ZigzagState(level, level_rules.timeframe, NO_CURSOR, atr_init(rules.atr_period))


def _check_state(state: ZigzagState, level_rules: PivotLevelRules, rules: StructureRules) -> None:
    if state.timeframe != level_rules.timeframe or state.atr.period != rules.atr_period:
        raise ValueError(
            f"拐点状态与规则不一致（{state.level}: 状态 {state.timeframe} / ATR{state.atr.period}，"
            f"规则 {level_rules.timeframe} / ATR{rules.atr_period}），需从零重建"
        )


def _view(state: ZigzagState, level_rules: PivotLevelRules, show: int) -> PivotLevel:
    """状态 → 契约视图。"""
    unit = state.atr.value if state.atr.value is not None and state.atr.value > 0 else None
    pending: PendingPivot | None = None
    oriented = state.leg != 0 and state.ext_px is not None and state.ext_ms is not None
    if oriented and unit is not None and state.last_close is not None:
        pending = PendingPivot(
            kind="high" if state.leg == 1 else "low",
            price=cast("float", state.ext_px),
            ms=cast("int", state.ext_ms),
            retrace_atr=abs(state.last_close - cast("float", state.ext_px)) / unit,
            need_atr=level_rules.n_atr,
        )
    confirmed = tuple(
        PivotPoint(
            kind=p.kind,
            price=p.price,
            extreme_ms=p.extreme_ms,
            confirmed_ms=p.confirmed_ms,
            swing_pct=p.swing_pct,
            swing_atr=p.swing_atr,
        )
        for p in state.confirmed[-show:]
    )
    return PivotLevel(
        level=state.level,
        timeframe=state.timeframe,
        unit_usd=unit,
        n=level_rules.n_atr,
        confirmed=confirmed,
        pending=pending,
    )


def step(
    state: ZigzagState, bars: Sequence[BarAgg], rules: StructureRules
) -> tuple[ZigzagState, PivotLevel]:
    """处理新收盘的 K 线并给出这一级的契约视图。

    Args:
        state: 上一状态（不被修改）。
        bars: 该级周期主场所的已收盘聚合条（1D / 1W 的早期历史可由 `_bars.from_htf` +
            `_bars.merge_history` 补足），升序；只处理 `open_ms > state.cursor_ms` 的条。
            尚未定向时更早的条用来回看高低极值。
        rules: 结构规则（`rules.pivots`）。

    Returns:
        `(新状态, PivotLevel)`：`confirmed` 取状态里最近 `pivots.show` 个；`unit_usd` 为当前 ATR14
        （不足为 None）；`pending` 由 `ext_px / ext_ms` 给出，
        `retrace_atr = |last_close − ext_px| ÷ ATR`，
        尚未定向或没有 ATR 时为 None。

    Raises:
        ValueError: 规则里没有这一级、状态与规则不一致或已损坏（应从零重建）、K 线周期不符或未升序。
    """
    level_rules = _level_rules(state.level, rules)
    _check_state(state, level_rules, rules)
    check_series(bars, state.timeframe)
    todo = pending_bars(bars, state.cursor_ms)
    before = state
    done = len(bars) - len(todo)
    extremes = _zigzag.extremes_of(bars[:done]) if todo and state.leg == 0 else None
    for offset, bar in enumerate(todo):
        if state.leg == 0:
            extremes = _zigzag.widen(extremes, bar)
        trail = bars[: done + offset + 1]
        state = _zigzag.advance(state, trail, level_rules.n_atr, extremes, rules.pivots.history_max)
    view = _view(state, level_rules, rules.pivots.show)
    _log.debug(
        "pivots_step",
        level=state.level,
        timeframe=state.timeframe,
        new_bars=len(todo),
        cursor_ms=state.cursor_ms,
        leg=state.leg,
        atr=state.atr.value,
        new_pivots=_new_count(before, state),
        pending_kind=view.pending.kind if view.pending else None,
        retrace_atr=view.pending.retrace_atr if view.pending else None,
    )
    return state, view


def _new_count(before: ZigzagState, after: ZigzagState) -> int:
    last_ms = before.confirmed[-1].confirmed_ms if before.confirmed else NO_CURSOR
    return sum(1 for p in after.confirmed if p.confirmed_ms > last_ms)


def rebuild(
    level: PivotLevelName, bars: Sequence[BarAgg], rules: StructureRules
) -> tuple[ZigzagState, PivotLevel]:
    """从零重建：`step(init_state(level, rules), bars, rules)`。"""
    return step(init_state(level, rules), bars, rules)


def build_pivots_block(levels: Sequence[PivotLevel], rules: StructureRules) -> PivotsBlock:
    """组装 `pivots` 块：三级按 small / mid / large 排好，`suspected` 固定为
    `{available: false, reason: rules.pivots.suspected_reason}`，`rule_version` 取规则版本。

    Raises:
        ValueError: `levels` 不是恰好三级各一个。
    """
    by_name = {level.level: level for level in levels}
    if len(levels) != len(PIVOT_LEVELS) or set(by_name) != set(PIVOT_LEVELS):
        raise ValueError(
            f"pivots 块需要 small / mid / large 三级各一个，收到 {[lv.level for lv in levels]}"
        )
    return PivotsBlock(
        levels=tuple(by_name[name] for name in PIVOT_LEVELS),
        suspected=Suspected(available=False, reason=rules.pivots.suspected_reason),
        rule_version=rules.rule_version,
    )
