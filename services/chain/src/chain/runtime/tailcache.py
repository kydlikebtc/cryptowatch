"""时间序列的进程内缓存：全景图每分钟要 7 天的分钟数据，不能每次整段重读。"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable

from common.logging import get_logger

__all__ = ["TailCache"]

_log = get_logger(__name__)


class TailCache[RowT]:
    """按时刻升序缓存一段序列：每次只重读最近 `tail_ms`，其余复用。

    - 尾部要重读，因为分钟条的买卖量、强平桶可能晚于条本身才定稿；
    - 隔 `reload_ms` 整段重读一次，这样行情库后来往前补的历史也看得到；None 表示从不整段重读
      （只用于本服务自己写、不会往回补的表）。

    只在计算线程里使用，同一时刻只有一轮计算，不加锁。
    """

    def __init__(
        self,
        load: Callable[[int, int], tuple[RowT, ...]],
        ts_of: Callable[[RowT], int],
        *,
        tail_ms: int,
        reload_ms: int | None,
        name: str = "",
    ) -> None:
        """`load(start_ms, end_ms)` 读左闭右开的一段，升序。"""
        self._load = load
        self._ts = ts_of
        self._tail_ms = tail_ms
        self._reload_ms = reload_ms
        self._name = name
        self._rows: tuple[RowT, ...] = ()
        self._start_ms: int | None = None
        self._end_ms = 0
        self._loaded_ms = 0

    def window(self, start_ms: int, end_ms: int) -> tuple[RowT, ...]:
        """`[start_ms, end_ms)` 内的全部行；读取失败时异常原样抛出，缓存保持不变。"""
        if self._needs_reload(start_ms, end_ms):
            rows = self._load(start_ms, end_ms)
            self._loaded_ms = end_ms
            _log.debug("tail_cache_loaded", cache=self._name, rows=len(rows), start_ms=start_ms)
        else:
            cut_ms = max(start_ms, self._end_ms - self._tail_ms)
            fresh = self._load(cut_ms, end_ms)
            lo = bisect_left(self._rows, start_ms, key=self._ts)
            hi = bisect_left(self._rows, cut_ms, key=self._ts)
            rows = self._rows[lo:hi] + fresh
        self._rows, self._start_ms, self._end_ms = rows, start_ms, end_ms
        return rows

    def _needs_reload(self, start_ms: int, end_ms: int) -> bool:
        if self._start_ms is None or start_ms < self._start_ms or end_ms < self._end_ms:
            return True
        if start_ms >= self._end_ms:
            return True
        return self._reload_ms is not None and end_ms - self._loaded_ms >= self._reload_ms
