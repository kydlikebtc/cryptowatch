"""可拨动的时钟。"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["ManualClock"]


@dataclass(slots=True)
class ManualClock:
    """满足 `common.clock.Clock`；测试里用 `advance` 推进时间。"""

    ms: int

    def now_ms(self) -> int:
        """当前（假的）UTC 毫秒。"""
        return self.ms

    def advance(self, delta_ms: int) -> None:
        """推进；不许倒退。"""
        if delta_ms < 0:
            raise ValueError("时钟不能倒退")
        self.ms += delta_ms
