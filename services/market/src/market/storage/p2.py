"""P2 新增的读写：强平桶、哨兵事件、计算器状态、推送投递记录、DVOL 历史、交割日痛点历史。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from typing import Final

from sqlalchemy import Connection, delete, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from common.logging import get_logger
from contract import SentinelEvent, canonical_json
from market.domain import DvolPoint
from market.domain_p2 import CalcStateRecord, Delivery, ExpiryStat, LiqBucket
from market.storage import StorageError
from market.storage.db import Db, upsert
from market.storage.models import DvolRow, table_of
from market.storage.models_p2 import (
    CalcStateRow,
    DeliveryRow,
    ExpiryStatRow,
    LiqBucketRow,
    SentinelEventRow,
)

__all__ = ["P2Repo"]

_log = get_logger(__name__)

_LIQ: Final = table_of(LiqBucketRow)
_EVENTS: Final = table_of(SentinelEventRow)
_STATES: Final = table_of(CalcStateRow)
_DELIVERIES: Final = table_of(DeliveryRow)
_EXPIRY: Final = table_of(ExpiryStatRow)
_DVOL: Final = table_of(DvolRow)
_IN_CHUNK: Final = 500
"""`IN (…)` 一次带的参数个数上限（SQLite 默认上限 999）。"""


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


def _events(op: str, payloads: Sequence[str]) -> tuple[SentinelEvent, ...]:
    try:
        return tuple(SentinelEvent.model_validate_json(payload) for payload in payloads)
    except ValueError as exc:  # pydantic.ValidationError 是 ValueError
        _log.error("sentinel_event_corrupt", op=op, error=type(exc).__name__)
        raise StorageError(f"库里的哨兵事件无法解析（{op}）: {type(exc).__name__}") from exc


class P2Repo:
    """`Store` 里 P2 新增的方法。"""

    _db: Db

    # ------------------------------------------------------------ 强平桶
    def upsert_liq_buckets(self, buckets: Sequence[LiqBucket]) -> int:
        rows = [asdict(bucket) for bucket in buckets]
        return self._db.write("upsert_liq_buckets", lambda conn: upsert(conn, _LIQ, rows))

    def liq_buckets(self, symbol: str, start_ms: int, end_ms: int) -> tuple[LiqBucket, ...]:
        stmt = (
            select(_LIQ)
            .where(_LIQ.c.symbol == symbol, _LIQ.c.open_ms >= start_ms, _LIQ.c.open_ms < end_ms)
            .order_by(_LIQ.c.open_ms, _LIQ.c.venue)
        )
        rows = self._db.read("liq_buckets", lambda conn: list(conn.execute(stmt)))
        return tuple(
            LiqBucket(
                r.venue,
                r.symbol,
                r.open_ms,
                r.long_usd,
                r.short_usd,
                r.events,
                bool(r.complete),
                bool(r.lower_bound),
            )
            for r in rows
        )

    # ------------------------------------------------------------ 哨兵事件
    def insert_sentinel_events(self, events: Sequence[SentinelEvent]) -> int:
        """`dedup_key + ts_ms` 已存在的事件原样保留（不覆盖），返回**新写入**的条数。"""
        rows = [_event_row(event) for event in events]
        if not rows:
            return 0
        stmt = sqlite_insert(_EVENTS).on_conflict_do_nothing(index_elements=["dedup_key", "ts_ms"])

        def run(conn: Connection) -> int:
            return sum(int(conn.execute(stmt, row).rowcount) for row in rows)

        inserted = self._db.write("insert_sentinel_events", run)
        _log.info("sentinel_events_stored", offered=len(rows), inserted=inserted)
        return inserted

    def sentinel_events(self, start_ms: int, end_ms: int) -> tuple[SentinelEvent, ...]:
        stmt = (
            select(_EVENTS.c.payload)
            .where(_EVENTS.c.ts_ms >= start_ms, _EVENTS.c.ts_ms < end_ms)
            .order_by(_EVENTS.c.ts_ms, _EVENTS.c.id)
        )
        payloads = self._db.read("sentinel_events", lambda conn: list(conn.scalars(stmt)))
        return _events("sentinel_events", payloads)

    def latest_sentinel_events(self, limit: int) -> tuple[SentinelEvent, ...]:
        if limit <= 0:
            return ()
        stmt = select(_EVENTS.c.payload).order_by(_EVENTS.c.ts_ms.desc(), _EVENTS.c.id).limit(limit)
        payloads = self._db.read("latest_sentinel_events", lambda conn: list(conn.scalars(stmt)))
        return _events("latest_sentinel_events", payloads)

    def sentinel_events_by_key(self, dedup_key: str, since_ms: int) -> tuple[SentinelEvent, ...]:
        stmt = (
            select(_EVENTS.c.payload)
            .where(_EVENTS.c.dedup_key == dedup_key, _EVENTS.c.ts_ms >= since_ms)
            .order_by(_EVENTS.c.ts_ms)
        )
        payloads = self._db.read("sentinel_events_by_key", lambda conn: list(conn.scalars(stmt)))
        return _events("sentinel_events_by_key", payloads)

    def prune_sentinel_events(self, cutoff_ms: int) -> int:
        """删除早于 `cutoff_ms` 的事件及其投递记录（同一事务），返回删除的事件条数。"""

        def run(conn: Connection) -> int:
            old_ids = select(_EVENTS.c.id).where(_EVENTS.c.ts_ms < cutoff_ms)
            conn.execute(delete(_DELIVERIES).where(_DELIVERIES.c.event_id.in_(old_ids)))
            return int(conn.execute(delete(_EVENTS).where(_EVENTS.c.ts_ms < cutoff_ms)).rowcount)

        deleted = self._db.write("prune_sentinel_events", run)
        _log.info("sentinel_events_pruned", cutoff_ms=cutoff_ms, deleted=deleted)
        return deleted

    def mark_events_backfilled(self, event_ids: Sequence[str]) -> int:
        """把这些事件标记为「重建 / 补算期产生」（只落库、不外推），返回本次新标记的条数。

        不在 `Store` 协议里（运行时用 `isinstance(store, BackfillMarker)` 判断有没有这项能力）。
        """
        ids = list(dict.fromkeys(event_ids))
        if not ids:
            return 0

        def run(conn: Connection) -> int:
            marked = 0
            for start in range(0, len(ids), _IN_CHUNK):
                stmt = (
                    update(_EVENTS)
                    .where(_EVENTS.c.id.in_(ids[start : start + _IN_CHUNK]))
                    .where(_EVENTS.c.backfilled.is_(False))
                    .values(backfilled=True)
                )
                marked += int(conn.execute(stmt).rowcount)
            return marked

        marked = self._db.write("mark_events_backfilled", run)
        _log.info("sentinel_events_backfilled", offered=len(ids), marked=marked)
        return marked

    def backfilled_event_ids(self, event_ids: Sequence[str]) -> frozenset[str]:
        """这些事件里带「重建 / 补算期产生」标记的那些的 id。"""
        ids = list(dict.fromkeys(event_ids))

        def run(conn: Connection) -> list[str]:
            found: list[str] = []
            for start in range(0, len(ids), _IN_CHUNK):
                stmt = (
                    select(_EVENTS.c.id)
                    .where(_EVENTS.c.id.in_(ids[start : start + _IN_CHUNK]))
                    .where(_EVENTS.c.backfilled.is_(True))
                )
                found.extend(conn.scalars(stmt))
            return found

        return frozenset(self._db.read("backfilled_event_ids", run)) if ids else frozenset()

    # ------------------------------------------------------------ 计算器状态
    def save_calc_state(self, record: CalcStateRecord) -> None:
        row = asdict(record)
        self._db.write("save_calc_state", lambda conn: upsert(conn, _STATES, [row]))

    def save_calc_states(
        self, records: Sequence[CalcStateRecord], *, replace: bool = False
    ) -> None:
        rows = [asdict(record) for record in records]

        def run(conn: Connection) -> None:
            if replace:
                conn.execute(delete(_STATES))
            if rows:
                upsert(conn, _STATES, rows)

        self._db.write("save_calc_states", run)

    def load_calc_state(self, key: str) -> CalcStateRecord | None:
        stmt = select(_STATES).where(_STATES.c.key == key)
        row = self._db.read("load_calc_state", lambda conn: conn.execute(stmt).first())
        if row is None:
            return None
        return CalcStateRecord(row.key, row.rule_version, row.cursor_ms, row.payload, row.saved_ms)

    def delete_calc_states(self) -> int:
        return self._db.write(
            "delete_calc_states", lambda conn: int(conn.execute(delete(_STATES)).rowcount)
        )

    # ------------------------------------------------------------ 推送投递记录
    def record_delivery(self, delivery: Delivery) -> None:
        row = asdict(delivery)
        self._db.write("record_delivery", lambda conn: upsert(conn, _DELIVERIES, [row]))

    def deliveries_for(self, event_ids: Sequence[str]) -> tuple[Delivery, ...]:
        ids = list(dict.fromkeys(event_ids))
        if not ids:
            return ()

        def run(conn: Connection) -> list[Delivery]:
            found: list[Delivery] = []
            for start in range(0, len(ids), _IN_CHUNK):
                stmt = select(_DELIVERIES).where(
                    _DELIVERIES.c.event_id.in_(ids[start : start + _IN_CHUNK])
                )
                found.extend(
                    Delivery(r.event_id, r.channel, r.status, r.attempts, r.ts_ms, r.error)
                    for r in conn.execute(stmt)
                )
            return found

        found = self._db.read("deliveries_for", run)
        return tuple(sorted(found, key=lambda d: (d.event_id, d.channel)))

    # ------------------------------------------------------------ DVOL 与痛点历史
    def upsert_dvol(self, points: Sequence[DvolPoint]) -> int:
        rows = [asdict(point) for point in points]
        return self._db.write("upsert_dvol", lambda conn: upsert(conn, _DVOL, rows))

    def dvol_points(self, symbol: str, start_ms: int, end_ms: int) -> tuple[DvolPoint, ...]:
        stmt = (
            select(_DVOL)
            .where(_DVOL.c.symbol == symbol, _DVOL.c.ts_ms >= start_ms, _DVOL.c.ts_ms < end_ms)
            .order_by(_DVOL.c.ts_ms)
        )
        rows = self._db.read("dvol_points", lambda conn: list(conn.execute(stmt)))
        return tuple(DvolPoint(r.symbol, r.ts_ms, r.value) for r in rows)

    def insert_expiry_stats(self, stats: Sequence[ExpiryStat]) -> int:
        rows = [asdict(stat) for stat in stats]
        return self._db.write("insert_expiry_stats", lambda conn: upsert(conn, _EXPIRY, rows))

    def expiry_stats(self, symbol: str, start_ms: int, end_ms: int) -> tuple[ExpiryStat, ...]:
        stmt = (
            select(_EXPIRY)
            .where(
                _EXPIRY.c.symbol == symbol, _EXPIRY.c.ts_ms >= start_ms, _EXPIRY.c.ts_ms < end_ms
            )
            .order_by(_EXPIRY.c.ts_ms, _EXPIRY.c.expiry)
        )
        rows = self._db.read("expiry_stats", lambda conn: list(conn.execute(stmt)))
        return tuple(ExpiryStat(r.symbol, r.ts_ms, r.expiry, r.max_pain, r.oi_base) for r in rows)
