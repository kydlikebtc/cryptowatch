"""流的常驻落库任务：成交流的主动买卖量桶、强平流的多空强平桶。

两者形态相同——每分钟一个桶，到一个写一个；流迭代意外结束就重启；退出时把没落库的写完。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from typing import Protocol

from common.logging import StructLogger, get_logger
from market.domain import TradeBucket
from market.domain_p2 import LiqBucket
from market.ports import LiqStream, Store, TradeStream
from market.ports_p6 import UnsentBuckets
from market.runtime.tuning import Tuning
from market.storage import StorageError

__all__ = ["LiqIngest", "TradeIngest"]

_log = get_logger(__name__)
Sleep = Callable[[float], Awaitable[None]]


class _BucketStream[BucketT](Protocol):
    def buckets(self, symbol: str) -> AsyncIterator[BucketT]: ...


class _BucketIngest[BucketT]:
    """一条「每分钟一个桶」的流的落库任务。

    桶到一个写一个；写库失败的桶留在内存里，下一个桶到来或退出时一并重试
    （最多留 `pending_buckets_max` 个，超出丢最旧的并记日志）。
    """

    def __init__(
        self,
        stream: _BucketStream[BucketT],
        write: Callable[[Sequence[BucketT]], int],
        symbol: str,
        tuning: Tuning,
        *,
        kind: str,
        log: StructLogger,
        sleep: Sleep,
    ) -> None:
        self._stream = stream
        self._write = write
        self._symbol = symbol
        self._tuning = tuning
        self._kind = kind
        self._sleep = sleep
        self._pending: tuple[BucketT, ...] = ()
        self._log = log

    @property
    def pending(self) -> int:
        """还没落库的桶数。"""
        return len(self._pending)

    def flush(self) -> bool:
        """把内存里的桶写库；成功（或没有待写的）返回 True。不抛异常。"""
        if not self._pending:
            return True
        try:
            self._write(self._pending)
        except StorageError:
            self._log.exception(f"{self._kind}_buckets_flush_failed", pending=len(self._pending))
            return False
        self._log.debug(f"{self._kind}_buckets_flushed", count=len(self._pending))
        self._pending = ()
        return True

    def _accept(self, bucket: BucketT) -> None:
        pending = (*self._pending, bucket)
        overflow = len(pending) - self._tuning.pending_buckets_max
        if overflow > 0:
            self._log.error(f"{self._kind}_buckets_dropped", dropped=overflow)
            pending = pending[overflow:]
        self._pending = pending
        self.flush()

    def _collect_unsent(self) -> None:
        """流停下时还攒着的修订桶一并落库。"""
        if not isinstance(self._stream, UnsentBuckets):
            return
        for bucket in self._stream.take_unsent():
            self._accept(bucket)

    async def run(self) -> None:
        """常驻直到被取消；取消时把没落库的桶写完再退出。"""
        try:
            while True:
                try:
                    async for bucket in self._stream.buckets(self._symbol):
                        self._accept(bucket)
                    self._log.warning(f"{self._kind}_stream_ended")
                except Exception:  # 协议要求流不向外抛网络异常；真抛了就重启，不让任务静默死掉
                    self._log.exception(f"{self._kind}_stream_crashed")
                self._collect_unsent()
                await self._sleep(self._tuning.stream_restart_s)
        finally:
            self._collect_unsent()
            flushed = self.flush()
            self._log.info(
                f"{self._kind}_ingest_stopped", flushed=flushed, pending=len(self._pending)
            )


class TradeIngest(_BucketIngest[TradeBucket]):
    """一条成交流的落库任务（`Store.upsert_trade_buckets`）。"""

    def __init__(
        self,
        stream: TradeStream,
        store: Store,
        symbol: str,
        tuning: Tuning,
        *,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        super().__init__(
            stream,
            lambda buckets: store.upsert_trade_buckets(buckets),
            symbol,
            tuning,
            kind="trade",
            log=_log.bind(venue=stream.venue, market=stream.market),
            sleep=sleep,
        )


class LiqIngest(_BucketIngest[LiqBucket]):
    """一条强平流的落库任务（`Store.upsert_liq_buckets`；`liq_burst` 规则从库里读它）。"""

    def __init__(
        self,
        stream: LiqStream,
        store: Store,
        symbol: str,
        tuning: Tuning,
        *,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        super().__init__(
            stream,
            lambda buckets: store.upsert_liq_buckets(buckets),
            symbol,
            tuning,
            kind="liq",
            log=_log.bind(venue=stream.venue, stream="liq"),
            sleep=sleep,
        )
