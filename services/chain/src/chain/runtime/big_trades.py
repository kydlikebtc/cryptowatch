"""大额成交流：边收边落库，并把上一轮之后新到的单元留给哨兵（规格 8.1 / 第 10 节）。"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from chain.domain import BigTradeCell
from chain.ports import BigTradeStream, CexStore
from common.logging import get_logger

__all__ = ["BigTradeIngest"]

_log = get_logger(__name__)


def _order(cell: BigTradeCell) -> tuple[int, str, float, int]:
    return cell.open_ms, cell.venue, cell.price_bin, cell.tier


class BigTradeIngest:
    """三条流共用一个缓冲。写库失败的单元留着，下次一起写（覆盖写，幂等）。"""

    def __init__(self, store: CexStore, symbol: str, *, max_rows: int) -> None:
        self._store = store
        self._symbol = symbol
        self._max = max_rows
        self._unsaved: list[BigTradeCell] = []
        self._unseen: list[BigTradeCell] = []
        self._lock = asyncio.Lock()

    async def consume(self, stream: BigTradeStream) -> None:
        """常驻消费一条流，直到被取消。"""
        async for cell in stream.cells(self._symbol):
            self._unsaved.append(cell)
            self._unseen.append(cell)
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

    def take_new(self) -> tuple[BigTradeCell, ...]:
        """上次取走之后新到的单元，按 `(open_ms, venue, price_bin, tier)` 升序。"""
        taken, self._unseen = self._unseen, []
        return tuple(sorted(taken, key=_order))

    def give_back(self, cells: Sequence[BigTradeCell]) -> None:
        """哨兵那一轮没做成：放回去，下一轮再看。"""
        self._unseen = [*cells, *self._unseen][-self._max :]

    def _drop_oldest(self, rows: list[BigTradeCell]) -> list[BigTradeCell]:
        kept = rows[len(rows) // 2 :]
        _log.error("big_trades_overflow", dropped=len(rows) - len(kept), max_rows=self._max)
        return kept
