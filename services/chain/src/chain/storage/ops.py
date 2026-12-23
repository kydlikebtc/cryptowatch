"""`OpsStore` 里与事件无关的部分：小时读数、计算器状态、权重占用、键值。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from sqlalchemy import delete, func, select

from chain.domain import BudgetMinute, CalcStateRecord, MetricPoint
from chain.storage.codec import RowCodec, budget_from_row, budget_to_row
from chain.storage.db import Db, insert_new, upsert
from chain.storage.models import HlBudgetMinuteRow, table_of
from chain.storage.models_ops import CalcStateRow, ChainMetricPointRow, KvMetaRow
from common.logging import get_logger

__all__ = ["OpsRepo"]

_log = get_logger(__name__)
_METRICS: Final = RowCodec(MetricPoint, ChainMetricPointRow)
_STATES: Final = RowCodec(CalcStateRecord, CalcStateRow)
_MINUTES: Final = table_of(HlBudgetMinuteRow)
_META: Final = table_of(KvMetaRow)


class OpsRepo:
    """读数、状态、权重占用与键值。方法语义见 `chain.ports_store.OpsStore`。"""

    _db: Db

    # ------------------------------------------------------------ 小时读数（规格 5.8）
    def insert_metric_points(self, points: Sequence[MetricPoint]) -> int:
        rows = _METRICS.rows(points)
        if not rows:
            return 0
        inserted = self._db.write(
            "insert_metric_points", lambda conn: insert_new(conn, _METRICS.table, rows)
        )
        _log.info(
            "metric_points_stored",
            offered=len(rows),
            inserted=inserted,
            nulls=sum(point.value is None for point in points),
        )
        return inserted

    def metric_points(
        self, metric: str, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[MetricPoint, ...]:
        c = _METRICS.table.c
        series = (c.metric == metric, c.symbol == symbol)
        stmt = _METRICS.select(*series, c.ts_ms >= start_ms, c.ts_ms < end_ms).order_by(c.ts_ms)
        return self._db.read("metric_points", lambda conn: _METRICS.load(conn, stmt))

    # ------------------------------------------------------------ 计算器状态
    def save_calc_state(self, record: CalcStateRecord) -> None:
        rows = _STATES.rows([record])
        self._db.write("save_calc_state", lambda conn: upsert(conn, _STATES.table, rows))
        _log.debug(
            "calc_state_saved",
            key=record.key,
            rule_version=record.rule_version,
            cursor_ms=record.cursor_ms,
            chars=len(record.payload),
        )

    def load_calc_state(self, key: str) -> CalcStateRecord | None:
        stmt = _STATES.select(_STATES.table.c.key == key)
        found = self._db.read("load_calc_state", lambda conn: _STATES.load(conn, stmt))
        return found[0] if found else None

    def delete_calc_states(self, prefix: str = "") -> int:
        # 用 substr 而不是 LIKE：键里的下划线在 LIKE 里是通配符，而且 LIKE 不分大小写
        table = _STATES.table
        matches = func.substr(table.c.key, 1, len(prefix)) == prefix
        deleted = self._db.write(
            "delete_calc_states",
            lambda conn: int(conn.execute(delete(table).where(matches)).rowcount),
        )
        _log.info("calc_states_deleted", prefix=prefix, deleted=deleted)
        return deleted

    # ------------------------------------------------------------ 权重占用
    def upsert_budget_minutes(self, rows: Sequence[BudgetMinute]) -> int:
        encoded = [budget_to_row(row) for row in rows]
        if not encoded:
            return 0
        return self._db.write("upsert_budget_minutes", lambda conn: upsert(conn, _MINUTES, encoded))

    def budget_minutes(self, start_ms: int, end_ms: int) -> tuple[BudgetMinute, ...]:
        c = _MINUTES.c
        stmt = select(_MINUTES).where(c.ts_ms >= start_ms, c.ts_ms < end_ms).order_by(c.ts_ms)
        rows = self._db.read("budget_minutes", lambda conn: list(conn.execute(stmt)))
        return tuple(budget_from_row(row) for row in rows)

    # ------------------------------------------------------------ 键值
    def get_meta(self, key: str) -> str | None:
        stmt = select(_META.c.value).where(_META.c.key == key)
        return self._db.read("get_meta", lambda conn: conn.scalars(stmt).first())

    def set_meta(self, key: str, value: str) -> None:
        row = {"key": key, "value": value}
        self._db.write("set_meta", lambda conn: upsert(conn, _META, [row]))
