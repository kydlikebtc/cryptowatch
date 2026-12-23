"""权重预算用的两种时间：不会倒退的时钟，与随 429 变慢的「有效时间」（规格 5.1）。"""

from __future__ import annotations

import math
from dataclasses import dataclass

from common.clock import Clock
from common.logging import get_logger

__all__ = ["Pace", "QuotaPacer", "SteadyClock"]

_log = get_logger(__name__)


class SteadyClock:
    """把墙上时钟包成只进不退：校时往回拨多少就补多少，额度回补与 60 秒窗口都不受影响。"""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._last_wall_ms = clock.now_ms()
        self._offset_ms = 0

    def now_ms(self) -> int:
        """只进不退的毫秒；没有回拨过时与墙上时钟相同。"""
        wall = self._clock.now_ms()
        if wall < self._last_wall_ms:
            back_ms = self._last_wall_ms - wall
            self._offset_ms += back_ms
            _log.warning("hl_budget_clock_went_back", back_ms=back_ms)
        self._last_wall_ms = wall
        return wall + self._offset_ms

    def to_wall_ms(self, steady_ms: int) -> int:
        """换回墙上时钟的时刻（对外的记账与展示用）。"""
        return steady_ms - self._offset_ms


class QuotaPacer:
    """把一个类别的长期均速压在配额以内：每放行 `cost`，下一次至少隔 `cost ÷ 配额` 分钟。"""

    def __init__(self, quota_per_min: float) -> None:
        self._quota_per_ms = quota_per_min / 60_000
        self._next_ms = 0.0

    def wait_ms(self, now_ms: int) -> int:
        """还要等多久才轮到下一次；0 = 现在就可以。"""
        return max(0, math.ceil(self._next_ms - now_ms))

    def charge(self, now_ms: int, cost: int, factor: float) -> None:
        """记一次放行；`factor` 是降速倍率（半速期间配额同比缩减）。"""
        self._next_ms = max(self._next_ms, now_ms) + cost / (self._quota_per_ms * factor)


@dataclass(frozen=True, slots=True)
class Pace:
    """额度按「有效时间」回补：正常 1 倍流逝，暂停期间停住，半速期间按 `factor` 倍流逝。

    不可变；收到 429 时用 `limited` 换成新的一份。时刻都来自 `SteadyClock`。

    Attributes:
        base_effective_ms: `pause_until_ms` 及之前的有效时间。
        pause_until_ms: 暂停到何时；从没被限流过时等于起始时刻。
        half_until_ms: 半速到何时。
    """

    factor: float
    base_effective_ms: float
    pause_until_ms: int
    half_until_ms: int

    @classmethod
    def started_at(cls, now_ms: int, factor: float) -> Pace:
        """从 `now_ms` 起正常运行。"""
        return cls(factor, 0.0, now_ms, now_ms)

    def limited(self, now_ms: int, pause_ms: int, half_ms: int) -> Pace:
        """现在收到 429：从头计时的暂停 + 其后的半速，不与上一次叠加。"""
        until = now_ms + pause_ms
        return Pace(self.factor, self.effective_ms(now_ms), until, until + half_ms)

    def is_paused(self, now_ms: int) -> bool:
        """是否在暂停中。"""
        return now_ms < self.pause_until_ms

    def factor_at(self, now_ms: int) -> float:
        """降速倍率：暂停与半速期间为 `factor`，其余为 1。"""
        return self.factor if now_ms < self.half_until_ms else 1.0

    def effective_ms(self, now_ms: int) -> float:
        """到 `now_ms` 为止累计的有效时间。"""
        if now_ms <= self.pause_until_ms:
            return self.base_effective_ms
        slow = min(now_ms, self.half_until_ms) - self.pause_until_ms
        normal = max(0, now_ms - self.half_until_ms)
        return self.base_effective_ms + slow * self.factor + normal

    def reached_at_ms(self, effective_ms: float) -> int:
        """有效时间走到 `effective_ms` 的时刻，向上取整（宁可晚 1 毫秒，不许提前放行）。"""
        need = effective_ms - self.base_effective_ms
        if need <= 0:
            return self.pause_until_ms
        slow_total = (self.half_until_ms - self.pause_until_ms) * self.factor
        if need <= slow_total and self.factor > 0:
            return self.pause_until_ms + math.ceil(need / self.factor)
        return self.half_until_ms + math.ceil(need - slow_total)
