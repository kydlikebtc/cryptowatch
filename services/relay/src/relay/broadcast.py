"""SSE 广播器：每个订阅者一个有界的块队列加「每个标的一条最新价」的槽位，发布永不等待。

慢消费者（队列满）会被直接关闭：它重连后会先收到当前全部块的事件，所以不会漏状态，
而广播方与其他订阅者完全不受影响。所有方法都必须在事件循环线程里调用。
"""

from __future__ import annotations

import asyncio
import itertools
from dataclasses import dataclass

from common.logging import get_logger
from contract import PriceTick

_log = get_logger(__name__)


class TooManySubscribersError(Exception):
    """订阅者数量已达上限。"""


class TooManyStreamsForKeyError(TooManySubscribersError):
    """同一个归属（会话）的订阅数已达上限。"""


@dataclass(frozen=True, slots=True)
class BlockEvent:
    """「某个块更新了」的通知；前端收到后带 ETag 去拉 `/api/blocks/{name}`。"""

    name: str
    content_hash: str
    generated_ms: int


# 事件流里的一条事件：块更新通知，或一条实时价。
type StreamEvent = BlockEvent | PriceTick


class Subscription:
    """一个订阅者的收件箱。`get()` 返回 None 表示已被广播器关闭。

    块事件进有界队列（满了由广播器关闭本订阅）；价格不进队列，每个标的只有一个「最新价」槽位，
    新价直接覆盖旧价——消费得再慢也只占 O(标的数) 的内存，且不会因为价格被踢。
    """

    def __init__(self, sub_id: int, queue_size: int, key: str | None = None) -> None:
        self.id = sub_id
        self.key = key
        self._queue: asyncio.Queue[BlockEvent | None] = asyncio.Queue(maxsize=queue_size)
        self._prices: dict[str, PriceTick] = {}
        self._wake = asyncio.Event()
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def pending(self) -> int:
        """还没被取走的事件数（块 + 各标的最新价）。"""
        return self._queue.qsize() + len(self._prices)

    async def get(self) -> StreamEvent | None:
        """下一条事件：先块（含关闭信号）、后价格；都没有就等。

        取出与返回之间没有挂起点，所以被 `wait_for` 超时取消不会丢事件。
        """
        while True:
            if not self._queue.empty():
                return self._queue.get_nowait()
            if self._prices:
                return self._prices.pop(next(iter(self._prices)))
            self._wake.clear()
            await self._wake.wait()

    def offer(self, event: BlockEvent) -> bool:
        """投递一条块事件；队列已满返回 False。"""
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            return False
        self._wake.set()
        return True

    def offer_price(self, tick: PriceTick) -> None:
        """放入该标的的最新价，覆盖还没发出去的旧价；永不失败、永不堆积。"""
        self._prices[tick.symbol] = tick
        self._wake.set()

    def close(self) -> None:
        """丢弃积压并放入关闭信号，让消费协程尽快结束。"""
        self._closed = True
        self._prices.clear()
        while not self._queue.empty():
            self._queue.get_nowait()
        self._queue.put_nowait(None)
        self._wake.set()


class Broadcaster:
    def __init__(
        self, *, queue_size: int, max_subscribers: int, max_per_key: int | None = None
    ) -> None:
        if queue_size <= 0 or max_subscribers <= 0:
            raise ValueError("queue_size / max_subscribers 必须为正")
        if max_per_key is not None and max_per_key <= 0:
            raise ValueError("max_per_key 必须为正")
        self._queue_size = queue_size
        self._max = max_subscribers
        self._max_per_key = max_per_key
        self._subs: dict[int, Subscription] = {}
        self._ids = itertools.count(1)

    @property
    def subscriber_count(self) -> int:
        return len(self._subs)

    @property
    def is_full(self) -> bool:
        return len(self._subs) >= self._max

    def count_for(self, key: str) -> int:
        """某个归属（如 `session:12`）当前的订阅数。"""
        return sum(1 for sub in self._subs.values() if sub.key == key)

    def key_is_full(self, key: str) -> bool:
        return self._max_per_key is not None and self.count_for(key) >= self._max_per_key

    def subscribe(self, key: str | None = None) -> Subscription:
        """
        Args:
            key: 订阅的归属；给了就受 `max_per_key` 限制，一个会话占不满全部名额。

        Raises:
            TooManyStreamsForKeyError: 该归属已达上限。
            TooManySubscribersError: 全局已达上限。
        """
        if key is not None and self.key_is_full(key):
            _log.warning("sse_key_cap_reached", key=key, max_per_key=self._max_per_key)
            raise TooManyStreamsForKeyError(f"{key} 的事件流已达上限 {self._max_per_key}")
        if self.is_full:
            _log.warning("sse_subscriber_cap_reached", max_subscribers=self._max)
            raise TooManySubscribersError(f"订阅者已达上限 {self._max}")
        sub = Subscription(next(self._ids), self._queue_size, key)
        self._subs[sub.id] = sub
        _log.info("sse_subscribed", subscriber_id=sub.id, key=key, subscribers=len(self._subs))
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        """幂等。"""
        if self._subs.pop(sub.id, None) is not None:
            _log.info("sse_unsubscribed", subscriber_id=sub.id, subscribers=len(self._subs))

    def publish(self, event: BlockEvent) -> int:
        """向所有订阅者投递，立即返回成功投递的个数；跟不上的订阅者被关闭并移除。"""
        delivered = 0
        dropped: list[int] = []
        for sub in tuple(self._subs.values()):
            if sub.offer(event):
                delivered += 1
            else:
                sub.close()
                dropped.append(sub.id)
        for sub_id in dropped:
            del self._subs[sub_id]
        if dropped:
            _log.warning("sse_slow_subscribers_dropped", subscriber_ids=dropped, block=event.name)
        _log.debug(  # 正常收块由写入口合成一条 `ingest_accepted`
            "block_broadcast",
            block=event.name,
            content_hash=event.content_hash,
            delivered=delivered,
            dropped=len(dropped),
        )
        return delivered

    def publish_price(self, tick: PriceTick) -> int:
        """向所有订阅者投递一条实时价，返回投递个数。价格只覆盖槽位，不会让任何订阅者被踢。"""
        for sub in self._subs.values():
            sub.offer_price(tick)
        delivered = len(self._subs)
        _log.debug(
            "price_broadcast",
            symbol=tick.symbol,
            price=tick.price,
            ts_ms=tick.ts_ms,
            delivered=delivered,
        )
        return delivered
