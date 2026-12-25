"""近一小时的发布计数：成功、重试、放弃各几次，写进状态文件供探活脚本打印。

按分钟分桶、只留最近 60 桶：占用固定，不随运行时间增长；精度是一分钟。时钟被回拨时，落在「将来」的桶
并进当前这一分钟——次数是真发生过的，丢掉会显得没有失败过。
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Final, Literal

from common.clock import Clock

__all__ = ["HourlyCounts", "Outcome", "PublishTotals"]

Outcome = Literal["ok", "retry", "gave_up"]
_MINUTE_MS: Final = 60_000
_BUCKETS: Final = 60


@dataclass(frozen=True, slots=True)
class PublishTotals:
    """一段时间里的次数。

    Attributes:
        ok: 发布成功的块数。
        retry: 失败后又重试的次数（同一个块重试两次算两次）。
        gave_up: 最终没发出去的块数：重试用完、被中继拒绝、程序出错，或者到点还没发出去被取消。
    """

    ok: int = 0
    retry: int = 0
    gave_up: int = 0

    def plus(self, other: PublishTotals) -> PublishTotals:
        return PublishTotals(
            **{f.name: getattr(self, f.name) + getattr(other, f.name) for f in fields(self)}
        )


class HourlyCounts:
    """滚动窗口；只在事件循环里用，不加锁。"""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._buckets: dict[int, PublishTotals] = {}

    def add(self, outcome: Outcome) -> None:
        minute = self._roll()
        seen = self._buckets.get(minute, PublishTotals())
        self._buckets[minute] = seen.plus(PublishTotals(**{outcome: 1}))

    def totals(self) -> PublishTotals:
        self._roll()
        total = PublishTotals()
        for bucket in self._buckets.values():
            total = total.plus(bucket)
        return total

    def _roll(self) -> int:
        """丢掉一小时以前的桶，把「将来」的并进当前分钟；返回当前分钟。"""
        now = self._clock.now_ms() // _MINUTE_MS
        kept: dict[int, PublishTotals] = {}
        for minute, bucket in self._buckets.items():
            if minute > now - _BUCKETS:
                at = min(minute, now)
                kept[at] = kept.get(at, PublishTotals()).plus(bucket)
        self._buckets = kept
        return now
