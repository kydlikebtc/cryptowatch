"""`P4Store` 里与疑似拐点有关的方法：样本行与组合库。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any, Final

from sqlalchemy import Connection, Row, and_, func, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from common.logging import get_logger
from market.p4.models import PivotComboStatRow, PivotSampleRow, p4_table
from market.storage.db import Db, upsert
from quant.pivots.combos import ComboStat
from quant.pivots.conditions import ConditionValue
from quant.pivots.truth import PivotKind, PivotRow

__all__ = ["PivotsRepo"]

_log = get_logger(__name__)
_P: Final = p4_table(PivotSampleRow)
_C: Final = p4_table(PivotComboStatRow)


def _dump(conditions: Sequence[ConditionValue]) -> str:
    return json.dumps([asdict(c) for c in conditions], ensure_ascii=False, allow_nan=False)


def _sample(row: Row[Any]) -> PivotRow:
    return PivotRow(
        bar_ms=row.bar_ms,
        kind=row.kind,
        conditions=tuple(ConditionValue(**item) for item in json.loads(row.conditions_json)),
        is_pivot=None if row.is_pivot is None else bool(row.is_pivot),
        decided_ms=row.decided_ms,
    )


def _combo(row: Row[Any]) -> ComboStat:
    flags = {name: bool(getattr(row, name)) for name in ("qualified", "active")}
    return ComboStat(**{**dict(row._mapping), **flags})


class PivotsRepo:
    """疑似拐点的样本行与每周重估结果。"""

    _db: Db
    symbol: str

    def insert_pivot_rows(self, rows: Sequence[PivotRow]) -> int:
        """追加样本行，返回新写入的行数。已存在的行原样保留：条件取值在首次写入时冻结。"""
        values = [
            {"symbol": self.symbol, "bar_ms": r.bar_ms, "kind": r.kind,
             "conditions_json": _dump(r.conditions), "is_pivot": r.is_pivot,
             "decided_ms": r.decided_ms}
            for r in rows
        ]  # fmt: skip
        if not values:
            return 0
        stmt = sqlite_insert(_P).on_conflict_do_nothing()

        def run(conn: Connection) -> int:
            return sum(int(conn.execute(stmt, value).rowcount) for value in values)

        inserted = self._db.write("p4_insert_pivot_rows", run)
        _log.info("p4_pivot_rows_stored", offered=len(values), inserted=inserted)
        return inserted

    def decide_pivot_rows(self, rows: Sequence[PivotRow]) -> int:
        """给**未决**的行补上判定，返回改动的行数。只看主键与 `is_pivot` / `decided_ms`。

        已决的行不会被改判；传入的条件取值被忽略（冻结的以库里为准）。

        Raises:
            ValueError: 传入的行本身还没有判定。
        """
        if any(r.is_pivot is None or r.decided_ms is None for r in rows):
            raise ValueError("只能写入已决的判定")

        def run(conn: Connection) -> int:
            changed = 0
            for row in rows:
                where = and_(
                    _P.c.symbol == self.symbol, _P.c.bar_ms == row.bar_ms,
                    _P.c.kind == row.kind, _P.c.is_pivot.is_(None),
                )  # fmt: skip
                values = {"is_pivot": row.is_pivot, "decided_ms": row.decided_ms}
                changed += int(conn.execute(update(_P).where(where).values(**values)).rowcount)
            return changed

        changed = self._db.write("p4_decide_pivot_rows", run) if rows else 0
        if rows:
            _log.info("p4_pivot_rows_decided", offered=len(rows), changed=changed)
        return changed

    def pivot_rows(
        self, start_ms: int, end_ms: int, kind: PivotKind | None = None
    ) -> tuple[PivotRow, ...]:
        """`bar_ms ∈ [start_ms, end_ms)` 的样本行，按 `(bar_ms, kind)` 升序。

        返回的是库里的最新状态；统计时要由调用方只取 `decided_ms ≤ 统计时刻` 的行。
        """
        where = [_P.c.symbol == self.symbol, _P.c.bar_ms >= start_ms, _P.c.bar_ms < end_ms]
        if kind is not None:
            where.append(_P.c.kind == kind)
        stmt = select(_P).where(and_(*where)).order_by(_P.c.bar_ms, _P.c.kind)
        found = self._db.read("p4_pivot_rows", lambda conn: list(conn.execute(stmt)))
        return tuple(_sample(row) for row in found)

    def upsert_combo_stats(self, stats: Sequence[ComboStat]) -> int:
        """写入某一周的重估结果（同一周重跑覆盖，结果由当时已决的行唯一确定）。"""
        rows = [asdict(stat) for stat in stats]
        return self._db.write("p4_upsert_combo_stats", lambda conn: upsert(conn, _C, rows))

    def combo_stats(self, week_ms: int) -> tuple[ComboStat, ...]:
        """某一周的全部组合，按 `(kind, combo_id)` 升序；那一周没重估过为空。"""
        stmt = select(_C).where(_C.c.week_ms == week_ms).order_by(_C.c.kind, _C.c.combo_id)
        rows = self._db.read("p4_combo_stats", lambda conn: list(conn.execute(stmt)))
        return tuple(_combo(row) for row in rows)

    def latest_combo_week(self, until_ms: int) -> int | None:
        """不晚于 `until_ms` 的最近一次重估的周；从未重估为 None。"""
        stmt = select(func.max(_C.c.week_ms)).where(_C.c.week_ms <= until_ms)
        found = self._db.read("p4_latest_combo_week", lambda conn: conn.execute(stmt).scalar_one())
        return None if found is None else int(found)
