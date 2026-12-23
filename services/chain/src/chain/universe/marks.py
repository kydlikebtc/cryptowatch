"""标的上下文与标记价区间（给强平识别用的「两次观测期间的最高 / 最低标记价」）。"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Final

from chain.domain import HlCtx, HlPositionCur

__all__ = ["MarkHistory"]

_MINUTE_MS: Final = 60_000
_KEEP_MINUTES: Final = 24 * 60
"""价格区间按分钟留一天；间隔更长的两次观测（冷层复查）只给有记录的部分。"""


@dataclass(slots=True)
class _Range:
    minute_ms: int
    lo: float
    hi: float


class MarkHistory:
    """最近的上下文 + 每分钟的标记价高低点。"""

    def __init__(self, max_age_ms: int) -> None:
        self._max_age_ms = max_age_ms
        self._ctx: HlCtx | None = None
        self._ranges: deque[_Range] = deque(maxlen=_KEEP_MINUTES)

    def add(self, ctx: HlCtx) -> None:
        """收到一条上下文；比手上的旧则忽略。"""
        if self._ctx is not None and ctx.ts_ms < self._ctx.ts_ms:
            return
        self._ctx = ctx
        minute_ms = ctx.ts_ms - ctx.ts_ms % _MINUTE_MS
        last = self._ranges[-1] if self._ranges else None
        if last is None or last.minute_ms != minute_ms:
            self._ranges.append(_Range(minute_ms, ctx.mark_price, ctx.mark_price))
        else:
            last.lo = min(last.lo, ctx.mark_price)
            last.hi = max(last.hi, ctx.mark_price)

    def current(self, now_ms: int) -> HlCtx | None:
        """最近的上下文；太久没更新为 None。"""
        fresh = self._ctx is not None and now_ms - self._ctx.ts_ms <= self._max_age_ms
        return self._ctx if fresh else None

    def age_ms(self, now_ms: int) -> int | None:
        """最近一条是多久之前收到的；从未收到为 None。"""
        return None if self._ctx is None else now_ms - self._ctx.ts_ms

    def range_between(
        self, prev: HlPositionCur | None, now_ms: int
    ) -> tuple[float | None, float | None]:
        """上次观测到现在的标记价区间；没有上次观测、或什么价格都没有时为 `(None, None)`。

        起点按整分钟取，区间至多偏宽一分钟；上次的标记价从当时的仓位名义额反推，所以重启后头一次
        轮询（内存里还没有历史）也有两端的价格可用。
        """
        if prev is None:
            return None, None
        values: list[float] = []
        start_ms = prev.ts_ms - prev.ts_ms % _MINUTE_MS
        for item in reversed(self._ranges):
            if item.minute_ms < start_ms:
                break
            values += (item.lo, item.hi)
        current = self.current(now_ms)
        if current is not None:
            values.append(current.mark_price)
        if prev.position is not None:
            values.append(prev.position.position_usd / abs(prev.position.size_base))
        return (min(values), max(values)) if values else (None, None)
