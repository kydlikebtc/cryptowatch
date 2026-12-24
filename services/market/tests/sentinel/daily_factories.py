"""日度数据哨兵测试共用的小工厂：连续若干天的点、只带日度数据的快照。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from market.sentinel.macro_facts import DailyValue, MacroFacts
from market.sentinel.types import Snapshot

from .factories import DAY, T0, snapshot

DATA_DAY = T0 + 120 * DAY
"""最新一个数据日的起点（UTC 0 点）。"""


def days(
    values: Mapping[int, float] | None = None, *, count: int = 100, usual: float = 1.0
) -> tuple[DailyValue, ...]:
    """到 `DATA_DAY` 为止连续 `count` 天，都是 `usual`；`values` 按「往前第几天」改写其中几天。"""
    changed = values or {}
    return tuple(
        DailyValue(DATA_DAY - back * DAY, changed.get(back, usual))
        for back in range(count - 1, -1, -1)
    )


def daily_snapshot(
    ts_ms: int, *, loss: Sequence[DailyValue] = (), caps: Sequence[DailyValue] = ()
) -> Snapshot:
    """没有日历、只有日度数据的一轮。"""
    facts = MacroFacts((), onchain_loss=tuple(loss), stablecoin_caps=tuple(caps))
    return snapshot(ts_ms, macro=facts)
