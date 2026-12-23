"""长回放事件与拐点的仓储。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from typing import Any, Final, Literal

from sqlalchemy import Connection, Engine, select

from quant.exchange import PivotLine
from quant.outcomes import OutcomeEvent
from research.storage._db import Db, table_of, upsert
from research.storage.models import EventRow, PivotRow

__all__ = ["EventRepo"]

_E: Final = table_of(EventRow)
_P: Final = table_of(PivotRow)


class EventRepo:
    """`r_events` / `r_pivots`。写入按主键幂等。"""

    def __init__(self, engine: Engine) -> None:
        self._db = Db(engine)

    def upsert_events(self, events: Sequence[OutcomeEvent]) -> int:
        """批量写入事件，返回写入行数。

        Raises:
            StorageError: 写库失败。
        """
        rows = [asdict(event) for event in events]
        return self._db.write("upsert_events", lambda conn: upsert(conn, _E, rows))

    def events(self, start_ms: int, end_ms: int) -> tuple[OutcomeEvent, ...]:
        """`ts_ms ∈ (start_ms, end_ms]` 的事件，按（时刻，事件 id）升序。"""
        stmt = (
            select(_E)
            .where(_E.c.ts_ms > start_ms, _E.c.ts_ms <= end_ms)
            .order_by(_E.c.ts_ms, _E.c.event_id)
        )

        def run(conn: Connection) -> tuple[OutcomeEvent, ...]:
            rows: list[Any] = list(conn.execute(stmt).mappings())
            return tuple(OutcomeEvent(**row) for row in rows)

        return self._db.read("events", run)

    def upsert_pivots(self, pivots: Sequence[PivotLine]) -> int:
        """批量写入已确认拐点，返回写入行数。

        Raises:
            StorageError: 写库失败。
        """
        rows = [asdict(pivot) for pivot in pivots]
        return self._db.write("upsert_pivots", lambda conn: upsert(conn, _P, rows))

    def pivots(
        self, level: Literal["small", "mid", "large"], start_ms: int, end_ms: int
    ) -> tuple[PivotLine, ...]:
        """`confirmed_ms ∈ (start_ms, end_ms]` 的拐点，按确认时刻升序。"""
        stmt = (
            select(_P)
            .where(
                _P.c.level == level, _P.c.confirmed_ms > start_ms, _P.c.confirmed_ms <= end_ms
            )
            .order_by(_P.c.confirmed_ms, _P.c.extreme_ms, _P.c.kind)
        )  # fmt: skip

        def run(conn: Connection) -> tuple[PivotLine, ...]:
            rows: list[Any] = list(conn.execute(stmt).mappings())
            return tuple(PivotLine(**row) for row in rows)

        return self._db.read("pivots", run)
