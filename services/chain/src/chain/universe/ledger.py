"""权重记账：滚动 60 秒窗口、逐分钟明细、429 次数（规格 5.1；`budget-report` 的依据）。"""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final

from chain.domain import BudgetCategory, BudgetMinute

__all__ = ["BudgetLedger"]

_MINUTE_MS: Final = 60_000
_DAY_MS: Final = 86_400_000


@dataclass(slots=True)
class _Minute:
    """正在累计的一分钟。"""

    used: int = 0
    peak: int = 0
    n_429: int = 0
    dropped: int = 0
    by_category: Counter[str] = field(default_factory=Counter)


class BudgetLedger:
    """滚动窗口按只进不退的时刻算，自然分钟按墙上时钟分。"""

    def __init__(self, wall_ms: int) -> None:
        self._grants: deque[tuple[int, int, BudgetCategory]] = deque()
        self._used = 0
        self._by_category: Counter[str] = Counter()
        self._limited: deque[int] = deque()
        self._minutes: dict[int, _Minute] = {}
        self._next_minute_ms = wall_ms - wall_ms % _MINUTE_MS
        self._last_drained_used = 0

    def spend(self, steady_ms: int, wall_ms: int, cost: int, category: BudgetCategory) -> int:
        """记一次放行，返回放行后的近 60 秒占用。"""
        self._grants.append((steady_ms, cost, category))
        self._used += cost
        self._by_category[category] += cost
        self._expire(steady_ms)
        minute = self._minute(wall_ms)
        minute.used += cost
        minute.by_category[category] += cost
        minute.peak = max(minute.peak, self._used)
        return self._used

    def note_429(self, steady_ms: int, wall_ms: int) -> int:
        """记一次 429，返回近 24 小时的次数。"""
        self._limited.append(steady_ms)
        self._minute(wall_ms).n_429 += 1
        return self.limited_24h(steady_ms)

    def note_dropped(self, wall_ms: int, count: int) -> None:
        """记下被挤掉的任务数。"""
        self._minute(wall_ms).dropped += count

    def window(self, steady_ms: int) -> tuple[int, Mapping[str, int]]:
        """`(steady_ms − 60 秒, steady_ms]` 的合计与分类别占用；没花过的类别缺键。"""
        self._expire(steady_ms)
        return self._used, {name: cost for name, cost in self._by_category.items() if cost}

    def limited_24h(self, steady_ms: int) -> int:
        """近 24 小时的 429 次数。"""
        while self._limited and self._limited[0] <= steady_ms - _DAY_MS:
            self._limited.popleft()
        return len(self._limited)

    def drain(self, wall_ms: int) -> tuple[BudgetMinute, ...]:
        """取走 `wall_ms` 所在分钟之前、还没取过的分钟，没有花费的也给，升序。"""
        out: list[BudgetMinute] = []
        current = wall_ms - wall_ms % _MINUTE_MS
        for start in range(self._next_minute_ms, current, _MINUTE_MS):
            minute = self._minutes.pop(start, None) or _Minute()
            # 一分钟刚开始时，滚动窗口里正好还是上一分钟花掉的全部。
            peak = max(minute.peak, self._last_drained_used)
            out.append(
                BudgetMinute(
                    start, minute.used, peak, dict(minute.by_category), minute.n_429, minute.dropped
                )
            )
            self._last_drained_used = minute.used
        self._next_minute_ms = max(self._next_minute_ms, current)
        return tuple(out)

    def _minute(self, wall_ms: int) -> _Minute:
        # 时钟回拨后不往已经取走的分钟里记，否则那部分永远取不到。
        start = max(wall_ms - wall_ms % _MINUTE_MS, self._next_minute_ms)
        return self._minutes.setdefault(start, _Minute())

    def _expire(self, steady_ms: int) -> None:
        while self._grants and self._grants[0][0] <= steady_ms - _MINUTE_MS:
            _, cost, category = self._grants.popleft()
            self._used -= cost
            self._by_category[category] -= cost
