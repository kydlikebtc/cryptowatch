"""宏观哨兵的输入：日历上的事件、刚公布的那些时刻前后的 1 分钟条，以及两种日度数据
（链上已实现亏损、稳定币总市值）。

由运行时组装后放进 `Snapshot.macro`；规则只读它，不自己查日历、不自己读库。
"""

from __future__ import annotations

from dataclasses import dataclass

from contract.macro import MacroEvent
from market.domain import Bar1m

__all__ = ["DailyValue", "MacroFacts", "ReleaseBars"]


@dataclass(frozen=True, slots=True)
class DailyValue:
    """日度数据的一个点。

    Attributes:
        day_ms: 该 UTC 日的起点（00:00）；这一天的值要到次日 00:00 之后才算完整。
        value: 当日的值，美元。
    """

    day_ms: int
    value: float


@dataclass(frozen=True, slots=True)
class ReleaseBars:
    """一个公布时刻的行情：公布后那一段，和往前各天同一时段的那一段。

    Attributes:
        ts_ms: 公布时刻（对齐到整分钟）。
        after: 主场所永续从 `ts_ms` 起 `settle_min` 分钟内**已收盘**的 1 分钟条，升序；可能缺条。
        base: 往前第 1、2 … 天同一 UTC 时段的 1 分钟条，由近到远；缺条的那天原样给出，由规则丢弃。
    """

    ts_ms: int
    after: tuple[Bar1m, ...]
    base: tuple[tuple[Bar1m, ...], ...]


@dataclass(frozen=True, slots=True)
class MacroFacts:
    """本轮的宏观输入。

    Attributes:
        events: 日历上的事件，升序；含刚过去不久的（块里只列未来的，过去的由运行时记着）。
        releases: 公布满 `settle_min`、还没过 `max_late_min` 的公布时刻的行情。
        onchain_loss: 链上已实现亏损，逐日、升序、正数；缺的日子就是没有那一项。
        stablecoin_caps: 稳定币总市值，逐日、升序；最后一项可能是当天、还在变，由规则自己剔除。
    """

    events: tuple[MacroEvent, ...]
    releases: tuple[ReleaseBars, ...] = ()
    onchain_loss: tuple[DailyValue, ...] = ()
    stablecoin_caps: tuple[DailyValue, ...] = ()

    def bars_of(self, ts_ms: int) -> ReleaseBars | None:
        """某个公布时刻的行情；运行时没给为 None。"""
        return next((item for item in self.releases if item.ts_ms == ts_ms), None)
