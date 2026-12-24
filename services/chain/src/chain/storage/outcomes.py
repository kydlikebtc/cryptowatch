"""`ChainStore` 里与哨兵事后表现有关的方法，语义见 `chain.ports_outcomes.OutcomeStore`。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from sqlalchemy import ColumnElement, Table, and_, exists

from chain.ports_outcomes import OutcomeGiveup
from chain.storage.codec import RowCodec
from chain.storage.db import Db, insert_new
from chain.storage.models_outcomes import (
    BaselineLabelRow,
    OutcomeEventRow,
    OutcomeGiveupRow,
    OutcomeRow,
)
from common.logging import get_logger
from quant.labels import Label
from quant.outcomes import Outcome, OutcomeEvent

__all__ = ["OutcomesRepo"]

_log = get_logger(__name__)
_EVENTS: Final = RowCodec(OutcomeEvent, OutcomeEventRow)
_OUTCOMES: Final = RowCodec(Outcome, OutcomeRow)
_GIVEUPS: Final = RowCodec(OutcomeGiveup, OutcomeGiveupRow)
_LABELS: Final = RowCodec(Label, BaselineLabelRow)


class OutcomesRepo:
    """登记的事件、回填结果、放弃记录、基准标签。"""

    _db: Db

    def _add(self, op: str, table: Table, rows: Sequence[dict[str, Any]]) -> int:
        """只写新行，返回新写入的行数。"""
        if not rows:
            return 0
        inserted = self._db.write(op, lambda conn: insert_new(conn, table, rows))
        _log.debug("outcome_rows_stored", op=op, offered=len(rows), inserted=inserted)
        return inserted

    # ------------------------------------------------------------ 登记
    def register_outcome_events(self, events: Sequence[OutcomeEvent]) -> int:
        return self._add("register_outcome_events", _EVENTS.table, _EVENTS.rows(events))

    def outcome_events(self, rule_version: str) -> tuple[OutcomeEvent, ...]:
        return self._events("outcome_events", _EVENTS.table.c.rule_version == rule_version)

    def pending_outcome_events(self, window_h: int, until_ms: int) -> tuple[OutcomeEvent, ...]:
        c = _EVENTS.table.c

        def settled(table: Table) -> ColumnElement[bool]:
            return exists().where(
                and_(table.c.event_id == c.event_id, table.c.window_h == window_h)
            )

        return self._events(
            "pending_outcome_events",
            c.ts_ms <= until_ms, ~settled(_OUTCOMES.table), ~settled(_GIVEUPS.table),
        )  # fmt: skip

    def _events(self, op: str, *where: ColumnElement[bool]) -> tuple[OutcomeEvent, ...]:
        c = _EVENTS.table.c
        stmt = _EVENTS.select(*where).order_by(c.ts_ms, c.event_id)
        return self._db.read(op, lambda conn: _EVENTS.load(conn, stmt))

    # ------------------------------------------------------------ 结果与放弃
    def insert_outcomes(self, outcomes: Sequence[Outcome]) -> int:
        return self._add("insert_outcomes", _OUTCOMES.table, _OUTCOMES.rows(outcomes))

    def outcomes(self, rule_version: str) -> tuple[Outcome, ...]:
        c, events = _OUTCOMES.table.c, _EVENTS.table.c
        stmt = (
            _OUTCOMES.select(events.rule_version == rule_version)
            .join_from(_OUTCOMES.table, _EVENTS.table, events.event_id == c.event_id)
            .order_by(c.event_id, c.window_h)
        )
        return self._db.read("outcomes", lambda conn: _OUTCOMES.load(conn, stmt))

    def insert_outcome_giveups(self, giveups: Sequence[OutcomeGiveup]) -> int:
        return self._add("insert_outcome_giveups", _GIVEUPS.table, _GIVEUPS.rows(giveups))

    def outcome_giveups(self) -> tuple[OutcomeGiveup, ...]:
        c = _GIVEUPS.table.c
        stmt = _GIVEUPS.select().order_by(c.event_id, c.window_h)
        return self._db.read("outcome_giveups", lambda conn: _GIVEUPS.load(conn, stmt))

    # ------------------------------------------------------------ 基准
    def insert_baseline_labels(self, rule_version: str, labels: Sequence[Label]) -> int:
        rows = [{**row, "rule_version": rule_version} for row in _LABELS.rows(labels)]
        return self._add("insert_baseline_labels", _LABELS.table, rows)

    def baseline_labels(self, rule_version: str, window_h: int, start_ms: int) -> tuple[Label, ...]:
        c = _LABELS.table.c
        series = (c.rule_version == rule_version, c.window_h == window_h, c.t_ms >= start_ms)
        stmt = _LABELS.select(*series).order_by(c.t_ms)
        return self._db.read("baseline_labels", lambda conn: _LABELS.load(conn, stmt))
