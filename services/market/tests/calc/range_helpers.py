"""箱体测试共用：默认规则、从预热状态起跑一段 K 线、已成立的标准箱体。"""

from __future__ import annotations

from contract import RangeInfo
from market.calc import range as range_calc
from market.calc.states import RangeState
from market.calc.types_p2 import RangeCtx
from market.domain_p2 import BarAgg
from market.rules.p2 import load_structure_rules

from .box_helpers import (
    FORMED_AT,
    box_bars,
    warm_range_state,
)

RULES = load_structure_rules()
NEXT = FORMED_AT + 1  # 箱体成立后下一根的下标


def run(
    bars: list[BarAgg], *, state: RangeState | None = None, price: float | None = None,
    now_ms: int | None = None,
) -> tuple[RangeState, RangeInfo]:  # fmt: skip
    start = warm_range_state(10_050.0) if state is None else state
    now = bars[-1].close_ms if now_ms is None else now_ms
    return range_calc.step(start, bars, RangeCtx(now, price), RULES)


def formed() -> tuple[RangeState, list[BarAgg]]:
    bars = box_bars()
    state, _ = run(bars)
    return state, bars
