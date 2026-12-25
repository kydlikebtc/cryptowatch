"""随时间往前滑的取数窗口：平时只重读尾部一小段，前面的沿用上一次读到的。

两处用它，都是「窗口 30 天、每次只前移一点」：强平哨兵的基线（两家场所八万多个桶，整段读一次要
三百毫秒左右），拐点盘面里的费率分位（每分钟一条，整段读一次要一百毫秒左右）。

前提是旧行不再变：强平桶走完后只在头几分钟里还会修订，费率快照写下就不动。写库中断后很久才补上的
行会落在尾部之外，靠定时整段重读一次兜底。
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from common.logging import get_logger
from market.runtime.tuning import HOUR_MS, MINUTE_MS

__all__ = ["SlidingWindow"]

_log = get_logger(__name__)
_TAIL_MS: Final = 10 * MINUTE_MS
_FULL_EVERY_MS: Final = HOUR_MS


@dataclass(frozen=True, slots=True)
class _Cached[T]:
    """已经读到的一段：`[start_ms, end_ms)` 内的全部行；`full_ms` 是最近一次整段读时的右端。"""

    start_ms: int
    end_ms: int
    full_ms: int
    rows: tuple[T, ...]


class SlidingWindow[T]:
    """一条流水线一个实例；只在计算线程里用。"""

    def __init__(
        self, name: str, fetch: Callable[[int, int], tuple[T, ...]], ts_ms: Callable[[T], int],
        *, tail_ms: int = _TAIL_MS, full_every_ms: int | None = _FULL_EVERY_MS,
    ) -> None:  # fmt: skip
        """
        Args:
            name: 日志里的名字。
            fetch: 读 `[start_ms, end_ms)` 内的全部行，按时刻升序。
            ts_ms: 一行的时刻。
            tail_ms: 每次重读上一段末尾的这么长；行不会再变时（历史回放）给 0。
            full_every_ms: 右端走过这么久就整段重读一次；None 表示不必（历史回放）。
        """
        self._name = name
        self._fetch = fetch
        self._ts_ms = ts_ms
        self._tail_ms = tail_ms
        self._full_every_ms = full_every_ms
        self._cached: _Cached[T] | None = None

    def _usable(self, start_ms: int, end_ms: int) -> _Cached[T] | None:
        """能接着用的那一段；第一次、窗口往回退或往前伸、隔得太久、该整段重读时为 None。"""
        cached = self._cached
        if cached is None or start_ms < cached.start_ms or end_ms < cached.end_ms:
            return None
        if start_ms >= cached.end_ms:
            return None
        due = self._full_every_ms is not None and end_ms - cached.full_ms >= self._full_every_ms
        return None if due else cached

    def read(self, start_ms: int, end_ms: int) -> tuple[T, ...]:
        """`[start_ms, end_ms)` 内的全部行，与直接读库逐条相同。

        Raises:
            StorageError: 读库失败；已有的那一段保持不变，下一次从它的末尾接着读。
        """
        cached = self._usable(start_ms, end_ms)
        if cached is None:
            rows = self._fetch(start_ms, end_ms)
            self._cached = _Cached(start_ms, end_ms, end_ms, rows)
            _log.debug("sliding_window_full", window=self._name, start_ms=start_ms, end_ms=end_ms,
                       rows=len(rows))  # fmt: skip
            return rows
        from_ms = max(start_ms, cached.end_ms - self._tail_ms)
        fresh = self._fetch(from_ms, end_ms)
        low = bisect_left(cached.rows, start_ms, key=self._ts_ms)
        high = bisect_left(cached.rows, from_ms, key=self._ts_ms)
        rows = (*cached.rows[low:high], *fresh)
        self._cached = _Cached(start_ms, end_ms, cached.full_ms, rows)
        return rows
