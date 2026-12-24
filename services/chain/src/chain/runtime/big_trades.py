"""大额成交流：边收边落库；哨兵按收完的窗口从库里读（规格 8.1，P5 规格第 3 节）。"""

from __future__ import annotations

import asyncio

from chain.domain import BigTradeCell
from chain.ports import BigTradeStream, CexStore
from chain.runtime.tuning import floor_to
from chain.sentinel import BigTradeWindow
from common.logging import get_logger

__all__ = ["BigTradeIngest", "closed_window"]

_log = get_logger(__name__)


def closed_window(
    store: CexStore, symbol: str, now_ms: int, *, window_ms: int, settle_ms: int
) -> BigTradeWindow:
    """最近一个收完且又等满 `settle_ms` 的窗口：一分钟的单元要在它走完几秒后才产出、落库。

    从库里读而不是用内存里新到的单元：重启前收到的也算在内，晚到的单元下一轮就看得到。

    Raises:
        chain.errors.StorageError: 读库失败。
    """
    end_ms = floor_to(now_ms - settle_ms, window_ms)
    start_ms = end_ms - window_ms
    return BigTradeWindow(start_ms, end_ms, store.big_trades(symbol, start_ms, end_ms))


class BigTradeIngest:
    """三条流共用一个缓冲。写库失败的单元留着，下次一起写（覆盖写，幂等）。"""

    def __init__(self, store: CexStore, symbol: str, *, max_rows: int) -> None:
        self._store = store
        self._symbol = symbol
        self._max = max_rows
        self._unsaved: list[BigTradeCell] = []
        self._lock = asyncio.Lock()

    async def consume(self, stream: BigTradeStream) -> None:
        """常驻消费一条流，直到被取消。"""
        async for cell in stream.cells(self._symbol):
            self._unsaved.append(cell)
            if len(self._unsaved) > self._max:
                self._unsaved = self._drop_oldest(self._unsaved)

    async def flush(self) -> bool:
        """落库攒下的单元；失败放回去并返回 False。"""
        async with self._lock:
            batch, self._unsaved = self._unsaved, []
            if not batch:
                return True
            try:
                await asyncio.to_thread(self._store.upsert_big_trades, tuple(batch))
            except BaseException as exc:
                self._unsaved = [*batch, *self._unsaved]
                if not isinstance(exc, Exception):
                    raise
                _log.error("big_trades_flush_failed", error=type(exc).__name__, rows=len(batch))
                return False
        return True

    def _drop_oldest(self, rows: list[BigTradeCell]) -> list[BigTradeCell]:
        kept = rows[len(rows) // 2 :]
        _log.error("big_trades_overflow", dropped=len(rows) - len(kept), max_rows=self._max)
        return kept
