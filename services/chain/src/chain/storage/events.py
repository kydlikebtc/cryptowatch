"""`OpsStore` 里的哨兵事件与投递记录，语义与 `market` 的同名表相同。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from sqlalchemy import Connection, Select, delete, select

from chain.domain import Delivery
from chain.errors import StorageError
from chain.storage.codec import RowCodec
from chain.storage.db import Db, insert_new, upsert
from chain.storage.models import table_of
from chain.storage.models_ops import NotifyDeliveryRow, SentinelEventRow
from common.logging import get_logger
from contract import SentinelEvent, canonical_json

__all__ = ["EventsRepo"]

_log = get_logger(__name__)
_EVENTS: Final = table_of(SentinelEventRow)
_DELIVERIES: Final = RowCodec(Delivery, NotifyDeliveryRow)
_IN_CHUNK: Final = 500
"""`IN (…)` 一次带的参数个数（旧版 SQLite 的上限是 999）。"""


def _event_row(event: SentinelEvent) -> dict[str, object]:
    return {
        "dedup_key": event.dedup_key,
        "ts_ms": event.ts_ms,
        "id": event.id,
        "rule_id": event.rule_id,
        "cat": event.cat,
        "severity": event.severity,
        "payload": canonical_json(event),
    }


class EventsRepo:
    """哨兵事件与投递。方法语义见 `chain.ports_store.OpsStore`。"""

    _db: Db

    def _load_events(self, op: str, stmt: Select[Any]) -> tuple[SentinelEvent, ...]:
        payloads = self._db.read(op, lambda conn: list(conn.scalars(stmt)))
        try:
            return tuple(SentinelEvent.model_validate_json(payload) for payload in payloads)
        except ValueError as exc:  # pydantic.ValidationError 是 ValueError
            _log.exception("sentinel_event_corrupt", op=op, error=type(exc).__name__)
            raise StorageError(f"库里的哨兵事件无法解析（{op}）: {type(exc).__name__}") from exc

    # ------------------------------------------------------------ 事件
    def insert_sentinel_events(self, events: Sequence[SentinelEvent]) -> int:
        rows = [_event_row(event) for event in events]
        if not rows:
            return 0
        inserted = self._db.write(
            "insert_sentinel_events", lambda conn: insert_new(conn, _EVENTS, rows)
        )
        _log.info("sentinel_events_stored", offered=len(rows), inserted=inserted)
        return inserted

    def sentinel_events(self, start_ms: int, end_ms: int) -> tuple[SentinelEvent, ...]:
        c = _EVENTS.c
        stmt = select(c.payload).where(c.ts_ms >= start_ms, c.ts_ms < end_ms)
        return self._load_events("sentinel_events", stmt.order_by(c.ts_ms, c.id))

    def latest_sentinel_events(self, limit: int) -> tuple[SentinelEvent, ...]:
        if limit <= 0:
            return ()
        stmt = select(_EVENTS.c.payload).order_by(_EVENTS.c.ts_ms.desc(), _EVENTS.c.id).limit(limit)
        return self._load_events("latest_sentinel_events", stmt)

    def sentinel_events_by_key(self, dedup_key: str, since_ms: int) -> tuple[SentinelEvent, ...]:
        c = _EVENTS.c
        stmt = select(c.payload).where(c.dedup_key == dedup_key, c.ts_ms >= since_ms)
        return self._load_events("sentinel_events_by_key", stmt.order_by(c.ts_ms))

    def prune_sentinel_events(self, cutoff_ms: int) -> int:
        deliveries = _DELIVERIES.table

        def run(conn: Connection) -> int:
            old_ids = select(_EVENTS.c.id).where(_EVENTS.c.ts_ms < cutoff_ms)
            conn.execute(delete(deliveries).where(deliveries.c.event_id.in_(old_ids)))
            return int(conn.execute(delete(_EVENTS).where(_EVENTS.c.ts_ms < cutoff_ms)).rowcount)

        deleted = self._db.write("prune_sentinel_events", run)
        _log.info("sentinel_events_pruned", cutoff_ms=cutoff_ms, deleted=deleted)
        return deleted

    # ------------------------------------------------------------ 投递
    def record_delivery(self, delivery: Delivery) -> None:
        rows = _DELIVERIES.rows([delivery])
        self._db.write("record_delivery", lambda conn: upsert(conn, _DELIVERIES.table, rows))

    def deliveries_for(self, event_ids: Sequence[str]) -> tuple[Delivery, ...]:
        ids = list(dict.fromkeys(event_ids))
        if not ids:
            return ()
        column = _DELIVERIES.table.c.event_id

        def run(conn: Connection) -> list[Delivery]:
            chunks = (ids[start : start + _IN_CHUNK] for start in range(0, len(ids), _IN_CHUNK))
            return [
                row
                for chunk in chunks
                for row in _DELIVERIES.load(conn, _DELIVERIES.select(column.in_(chunk)))
            ]

        found = self._db.read("deliveries_for", run)
        return tuple(sorted(found, key=lambda d: (d.event_id, d.channel)))
