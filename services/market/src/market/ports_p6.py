"""P6 新增的端口：公开成交翻页、小时主动买卖量、它们的存储，以及停流时没交出的修订桶。

约定同 `market.ports`：全部 `runtime_checkable`，运行时按能力判断；采集失败抛
`netkit.CollectorError` 的子类。`Store` 的方法清单在地基阶段定稿，新增的读写另立协议，
`MarketRepo` 一并实现。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from market.domain import MarketKind, TradeBucket, Venue
from market.domain_p6 import TakerHour, TradeFillBatch, TradePrint

__all__ = [
    "TakerHourSource",
    "TakerHourStore",
    "TradeFillStore",
    "TradeHistorySource",
    "UnsentBuckets",
]


@runtime_checkable
class UnsentBuckets[BucketT_co](Protocol):
    """停下时可能还攒着修订桶的流。

    迭代被取消时没法再往外产出，攒着的修订放在这里由消费方取走落库；否则停机前那一分钟
    会永远停在修订之前的样子。
    """

    def take_unsent(self) -> tuple[BucketT_co, ...]:
        """取走上一次迭代结束时没交出的桶；没有为空，重复调用不重复给。"""
        ...


@runtime_checkable
class TradeHistorySource(Protocol):
    """能按成交编号往回翻页的公开成交接口。"""

    @property
    def venue(self) -> Venue: ...

    async def fetch_trades_before(
        self, symbol: str, before_id: int | None, limit: int
    ) -> tuple[TradePrint, ...]:
        """编号小于 `before_id` 的最近至多 `limit` 笔（None 为最新一页），按编号升序。

        只保证返回的内容与响应一致；编号是否连续由调用方检查。
        """
        ...


@runtime_checkable
class TakerHourSource(Protocol):
    """能给出官方小时主动买卖量的采集器。"""

    async def fetch_taker_hours(
        self, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[TakerHour, ...]:
        """开盘时刻落在 `[start_ms, end_ms)` 内、**已经定稿**的整点小时，升序、无重复。"""
        ...


@runtime_checkable
class TakerHourStore(Protocol):
    """官方小时主动买卖量的读写。"""

    def upsert_taker_hours(self, hours: Sequence[TakerHour]) -> int: ...

    def taker_hours(
        self, venue: Venue, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[TakerHour, ...]:
        """开盘时刻落在 `[start_ms, end_ms)` 内的，升序。"""
        ...


@runtime_checkable
class TradeFillStore(Protocol):
    """成交回补要用的读写。"""

    def flow_gap_minutes(
        self, venue: Venue, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[int, ...]:
        """有 1m K 线、但没有可用主动买卖量的分钟，升序。"""
        ...

    def fill_batches(
        self, venue: Venue, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[TradeFillBatch, ...]:
        """与 `[start_ms, end_ms)` 有交集的批次记录，按起点升序。"""
        ...

    def commit_trade_fill(self, batch: TradeFillBatch, buckets: Sequence[TradeBucket]) -> int:
        """在同一个事务里写入补好的桶与这一批的记录，返回实际写入的分钟数。

        已有的完整桶不覆盖（唯一例外见 `market.storage.p6`），所以与实时成交流同时写也安全。
        """
        ...
