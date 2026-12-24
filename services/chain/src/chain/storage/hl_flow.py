"""`HlFlowStore` 的实现：仓位变动表按地址汇总（P6 规格 4.2）。

主键以时刻打头，时间窗直接定位到要读的那一段，不会随保留期变长而变慢；
`EXPLAIN QUERY PLAN` 有测试钉住。
"""

from __future__ import annotations

from typing import Any, Final

from sqlalchemy import Connection, Select, func, select

from chain.domain import PositionEdge
from chain.storage.db import Db
from chain.storage.models import HlPositionChangeRow, table_of

__all__ = ["HlFlowRepo", "edge_statements"]

type _Rows = Select[*tuple[Any, ...]]

_CHANGES: Final = table_of(HlPositionChangeRow)


def edge_statements(
    symbol: str, start_ms: int, end_ms: int
) -> tuple[Select[*tuple[Any, ...]], Select[*tuple[Any, ...]]]:
    """（首次变化与次数, 末次变化）两条语句。

    SQLite 保证：语句里只有一个 `min()` 或 `max()` 时，没有聚合的列取自最小 / 最大的那一行。
    所以首末要分两条写，合在一起取到的是哪一行就没有保证了。
    """
    c = _CHANGES.c
    where = (c.symbol == symbol, c.ts_ms >= start_ms, c.ts_ms < end_ms)
    first = select(c.address, func.min(c.ts_ms), c.prev_size, c.new_size, func.count())
    last = select(c.address, func.max(c.ts_ms), c.new_size)
    return (
        first.where(*where).group_by(c.address).order_by(c.address),
        last.where(*where).group_by(c.address).order_by(c.address),
    )


class HlFlowRepo:
    """方法语义见 `chain.ports_flow.HlFlowStore`。"""

    _db: Db

    def position_edges(self, symbol: str, start_ms: int, end_ms: int) -> tuple[PositionEdge, ...]:
        first, last = edge_statements(symbol, start_ms, end_ms)

        def load(conn: Connection) -> tuple[PositionEdge, ...]:
            # 两条语句在同一个只读快照里，地址集合必然相同
            ends = {row[0]: row[2] for row in conn.execute(last)}
            return tuple(
                PositionEdge(row[0], row[1], row[2], row[3], ends[row[0]], row[4])
                for row in conn.execute(first)
            )

        return self._db.read("position_edges", load)
