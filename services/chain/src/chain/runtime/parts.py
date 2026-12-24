"""运行时各部件之间的接口：数据源的分组、被注入对象的窄协议、最近一份块的公告板。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from chain.domain import BudgetMinute, HlProfile, HlTag
from chain.ports import (
    BigTradeStream,
    CexCollector,
    HlInfoSource,
    HlLeaderboardSource,
    HlStream,
    MarketReader,
)
from chain.universe import UniverseSnapshot, WeightBudget
from contract import CexPositionsBlock, CexVenue, HlPositionsBlock, LiqEstBlock

__all__ = [
    "Board",
    "BudgetLedger",
    "HlSources",
    "ProfileLike",
    "Sources",
    "Stamped",
    "UniverseLike",
    "fresh",
]


class BudgetLedger(Protocol):
    """`WeightBudget` 里记账要用的部分。"""

    def drain_minutes(self) -> tuple[BudgetMinute, ...]: ...


class UniverseLike(Protocol):
    """`UniverseRunner` 里运行时要用的部分。"""

    async def run(self) -> None: ...

    async def run_once(self, budget_weight: int) -> None: ...

    def snapshot(self) -> UniverseSnapshot: ...

    def set_profile_queue(self, addresses: Sequence[str]) -> None: ...

    def apply_tag(self, address: str, tag: HlTag, tag_version: str) -> None: ...

    async def import_addresses(self, addresses: Sequence[str]) -> int: ...


class ProfileLike(Protocol):
    """`ProfileService` 里运行时要用的部分。"""

    async def refresh(self, address: str) -> tuple[HlProfile, HlProfile]: ...


@dataclass(frozen=True, slots=True)
class HlSources:
    """Hyperliquid 的四件套；共用同一个权重预算。"""

    budget: WeightBudget
    info: HlInfoSource
    stream: HlStream
    leaderboard: HlLeaderboardSource


@dataclass(frozen=True, slots=True)
class Sources:
    """全部数据源。

    Attributes:
        hl: 配置里停用、或构造失败时为 None。
        cex, big: 只含配置启用的场所。
    """

    hl: HlSources | None
    cex: tuple[CexCollector, ...]
    big: tuple[BigTradeStream, ...]
    market: MarketReader


@dataclass(frozen=True, slots=True)
class Stamped[T]:
    """一份产物与它的计算时刻。"""

    value: T
    ts_ms: int


@dataclass(slots=True)
class Board:
    """最近一份成功算出的块；快、慢两条车道靠它交换数据（只在事件循环线程里读写）。

    Attributes:
        cex_cursors: 与 `cex` 同一次推进得到的批次游标。两个字段总是一起换，中间不让出事件循环，
            小时读数才不会拿旧的块配新的游标。
    """

    hl: Stamped[HlPositionsBlock] | None = field(default=None)
    cex: Stamped[CexPositionsBlock] | None = field(default=None)
    liq_est: Stamped[LiqEstBlock] | None = field(default=None)
    cex_cursors: Mapping[CexVenue, int] = field(default_factory=dict)


def fresh[T](slot: Stamped[T] | None, now_ms: int, max_age_ms: int) -> T | None:
    """没有、或已经超过 `max_age_ms` 没更新时为 None：旧块不该再喂给梯度与哨兵。"""
    if slot is None or now_ms - slot.ts_ms > max_age_ms:
        return None
    return slot.value
