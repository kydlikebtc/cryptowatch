"""破位测试共用：在下标 B 被破位的标准箱体、成交量基线、从空状态喂到破位、逐根喂后续 K 线。"""

from __future__ import annotations

import dataclasses
from typing import Literal

from contract import Breakout
from market.calc import breakout as breakout_calc
from market.calc.states import (
    Box,
    BreakoutState,
    ClosedBox,
    RangeState,
)
from market.calc.types_p2 import BreakoutCtx
from market.domain_p2 import BarAgg
from market.rules.p2 import load_structure_rules

from .box_helpers import (
    BOX_HIGH,
    BOX_LOW,
    H,
    closed_box,
    mk,
    open_ms,
    warm_range_state,
)

RULES = load_structure_rules()
B = 120  # 破位那根的下标：前面 0–119 共 120 根作成交量基线
BASE = [mk(i, 9_000.0, 9_050.0) for i in range(B)]  # 每根成交量 100


def broken(
    exit_dir: Literal[1, -1] = 1, *, high: float = BOX_HIGH, low: float = BOX_LOW,
    vol: float = 100.0, tf: Literal["4h", "1h"] = "4h",
) -> ClosedBox:  # fmt: skip
    """在下标 B 那一根被破位的箱体（箱体本身占 B − 8 … B）。"""
    return closed_box(B - 8, 9, high=high, low=low, exit_dir=exit_dir, tf=tf, vol=vol)


def range_state(
    cursor_index: int, *closed: ClosedBox, active: Box | None = None,
    tf: Literal["4h", "1h"] = "4h",
) -> RangeState:  # fmt: skip
    base = warm_range_state(9_050.0, tf=tf, closed=closed)
    return dataclasses.replace(base, cursor_ms=open_ms(cursor_index, tf), active=active)


def start(
    breaker: BarAgg, box: ClosedBox, *, bars: list[BarAgg] | None = None
) -> tuple[BreakoutState, Breakout | None, list[BarAgg]]:
    """从空状态喂到破位那一根。"""
    seen = [*(BASE if bars is None else bars), breaker]
    ctx = BreakoutCtx(breaker.close_ms, range_state(B, box))
    state, view = breakout_calc.step(breakout_calc.init_state("4h"), seen, ctx, RULES)
    return state, view, seen


def feed(
    state: BreakoutState, seen: list[BarAgg], more: list[BarAgg], box: ClosedBox,
    *, active: Box | None = None, now_ms: int | None = None,
) -> tuple[BreakoutState, Breakout | None]:  # fmt: skip
    """逐根喂后续 K 线（每根都配上处理到同一根的箱体状态）。"""
    view: Breakout | None = None
    for bar in more:
        seen.append(bar)
        index = (bar.open_ms - open_ms(0)) // (4 * H)
        formed = active if active is not None and active.formed_ms <= bar.close_ms else None
        now = bar.close_ms if now_ms is None else now_ms
        ctx = BreakoutCtx(now, range_state(index, box, active=formed))
        state, view = breakout_calc.step(state, seen, ctx, RULES)
    return state, view


UP_BREAKER = mk(B, 10_200.0, 10_300.0)  # 收 10,300 > 确认位 10,250，最高 10,300
DN_BREAKER = mk(B, 9_900.0, 9_900.0)  # 收 9,900 < 确认位 9,950，最低 9,900
