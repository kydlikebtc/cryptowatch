"""可注入时钟：业务代码一律通过 `Clock` 取时间，不直接调用 `time.time()`。"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

_NS_PER_MS = 1_000_000


@runtime_checkable
class Clock(Protocol):
    """时钟协议。"""

    def now_ms(self) -> int:
        """当前 UTC 时刻，Unix 毫秒。"""
        ...


@dataclass(frozen=True, slots=True)
class SystemClock:
    """生产用时钟：读取系统时间。"""

    def now_ms(self) -> int:
        return time.time_ns() // _NS_PER_MS


@dataclass(frozen=True, slots=True)
class FixedClock:
    """测试用时钟：永远返回构造时给定的时刻；需要推进时间时用 `advanced()` 得到新实例。"""

    ms: int

    def __post_init__(self) -> None:
        if self.ms < 0:
            raise ValueError(f"ms 不能为负数: {self.ms}")

    def now_ms(self) -> int:
        return self.ms

    def advanced(self, delta_ms: int) -> FixedClock:
        """返回推进 `delta_ms` 毫秒后的新时钟（原实例不变）。"""
        return FixedClock(self.ms + delta_ms)
