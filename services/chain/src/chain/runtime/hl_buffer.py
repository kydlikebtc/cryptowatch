"""HL 的写缓冲：回调只往内存里放，隔几秒整批落库一次。

运行器逐个 await 回调；每条都开一次事务的话，写库的延迟会直接拖慢轮询与成交流。写库失败时整批
放回去下次再写（全部是幂等的 upsert），所以短暂的库故障不丢数据；进程崩溃最多丢最近几秒。
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field

from chain.domain import (
    HlCohortRow,
    HlLiqEventRow,
    HlPositionChange,
    HlPositionCur,
    HlTrackedTrade,
)
from chain.ports import HlStore
from common.logging import get_logger

__all__ = ["HlWriteBuffer"]

_log = get_logger(__name__)


@dataclass(slots=True)
class _Pending:
    """一批还没落库的行；键与各表主键一致，后来的覆盖先来的。"""

    positions: dict[tuple[str, str], HlPositionCur] = field(default_factory=dict)
    changes: dict[tuple[int, str, str], HlPositionChange] = field(default_factory=dict)
    trades: dict[tuple[int, str], HlTrackedTrade] = field(default_factory=dict)
    cohorts: dict[tuple[float, str, str], HlCohortRow] = field(default_factory=dict)
    liq_events: dict[tuple[int, str], HlLiqEventRow] = field(default_factory=dict)

    def rows(self) -> int:
        return sum(
            len(part)
            for part in (self.positions, self.changes, self.trades, self.cohorts, self.liq_events)
        )


class HlWriteBuffer:
    """见模块说明。`add_*` 只在事件循环线程里调用。"""

    def __init__(self, store: HlStore, *, max_rows: int) -> None:
        """`max_rows` 是**每张表**最多攒多少行；写库持续失败时丢弃最旧的并记日志。"""
        self._store = store
        self._max = max_rows
        self._pending = _Pending()
        self._lock = asyncio.Lock()

    def add_position(self, cur: HlPositionCur) -> None:
        self._pending.positions[cur.address, cur.symbol] = cur

    def add_change(self, change: HlPositionChange) -> None:
        self._pending.changes[change.ts_ms, change.address, change.symbol] = change

    def add_trades(self, trades: Sequence[HlTrackedTrade]) -> None:
        self._pending.trades.update(((t.tid, t.address), t) for t in trades)

    def add_cohorts(self, rows: Sequence[HlCohortRow]) -> None:
        self._pending.cohorts.update(((r.band_lo, r.side, r.address), r) for r in rows)

    def add_liq_event(self, row: HlLiqEventRow) -> None:
        self._pending.liq_events[row.ts_ms, row.address] = row

    @property
    def rows(self) -> int:
        """还没落库的行数。"""
        return self._pending.rows()

    async def flush(self) -> bool:
        """把攒下的行写进库；失败放回去并返回 False。"""
        async with self._lock:
            batch, self._pending = self._pending, _Pending()
            if not batch.rows():
                return True
            try:
                await asyncio.to_thread(self._write, batch)
            except BaseException as exc:
                self._put_back(batch)
                if not isinstance(exc, Exception):
                    raise  # 被取消：行已放回，停机时的最后一次 flush 会重写（幂等）
                _log.error(
                    "hl_flush_failed", error=type(exc).__name__, detail=str(exc)[:200],
                    rows=self._pending.rows(),
                )  # fmt: skip
                return False
        return True

    def _write(self, batch: _Pending) -> None:
        self._store.upsert_positions(tuple(batch.positions.values()))
        self._store.insert_position_changes(tuple(batch.changes.values()))
        self._store.insert_tracked_trades(tuple(batch.trades.values()))
        self._store.upsert_cohorts(tuple(batch.cohorts.values()))
        self._store.upsert_hl_liq_events(tuple(batch.liq_events.values()))

    def _put_back(self, batch: _Pending) -> None:
        newer = self._pending
        self._pending = _Pending(
            positions=self._merged("positions", batch.positions, newer.positions),
            changes=self._merged("changes", batch.changes, newer.changes),
            trades=self._merged("trades", batch.trades, newer.trades),
            cohorts=self._merged("cohorts", batch.cohorts, newer.cohorts),
            liq_events=self._merged("liq_events", batch.liq_events, newer.liq_events),
        )

    def _merged[K, V](self, table: str, older: dict[K, V], newer: dict[K, V]) -> dict[K, V]:
        merged = older | newer
        excess = len(merged) - self._max
        if excess <= 0:
            return merged
        _log.error("hl_buffer_overflow", table=table, dropped=excess, max_rows=self._max)
        return dict(list(merged.items())[excess:])
