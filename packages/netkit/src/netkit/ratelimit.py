"""异步令牌桶：按「每秒补充速率 + 桶容量」限流，支持带权重的请求。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

__all__ = ["TokenBucket"]


class TokenBucket:
    """令牌桶。

    `acquire(cost)` 取走 `cost` 个令牌，不够就等到补足为止。等待在锁内进行，
    因此并发调用按到达顺序排队，不会出现大权重请求被饿死。
    """

    def __init__(
        self,
        rate_per_s: float,
        capacity: float,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if rate_per_s <= 0 or capacity <= 0:
            raise ValueError(
                f"rate_per_s 与 capacity 必须为正数: rate={rate_per_s}, capacity={capacity}"
            )
        self._rate = rate_per_s
        self._capacity = capacity
        self._monotonic = monotonic
        self._sleep = sleep
        self._tokens = capacity
        self._updated = monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self, cost: float = 1.0) -> float:
        """取走 `cost` 个令牌，返回为此等待的秒数。

        `cost` 超过桶容量时按容量计（否则永远等不到），调用方应保证容量不小于最大单次权重。
        """
        if cost <= 0:
            raise ValueError(f"cost 必须为正数: {cost}")
        need = min(cost, self._capacity)
        async with self._lock:
            self._refill()
            waited = 0.0
            if self._tokens < need:
                waited = (need - self._tokens) / self._rate
                await self._sleep(waited)
                self._refill()
            # 浮点误差可能让补充后略小于 need，直接归零即可。
            self._tokens = max(0.0, self._tokens - need)
            return waited

    def _refill(self) -> None:
        now = self._monotonic()
        elapsed = max(0.0, now - self._updated)
        self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
        self._updated = now
