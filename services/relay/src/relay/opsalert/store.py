"""运维告警的存储：告警、投递记录、首次启用的时刻。

与 `relay.admin.store` 同样的约定：登录库同一个文件上的另一个引擎，写入借用 `Database.write()`
的进程内写锁，事务的第一条就是写语句——这样不会把用户的登录挤成「库被锁」。只在有变化时写。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, Final, cast

from sqlalchemy import delete, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import sessionmaker

from common.logging import get_logger
from relay.db import Database, DatabaseError, _create_engine
from relay.opsalert.book import Book
from relay.opsalert.model import Alert
from relay.opsalert.tables import AlertRow, DeliveryRow, MarkRow, OpsBase
from sentinelkit import Delivery, DeliveryStatus

__all__ = ["OpsStore"]

_log = get_logger(__name__)

_OPEN: Final = "open"
_RESOLVED: Final = "resolved"
_INSTALLED: Final = "installed"


def _dump(alert: Alert) -> str:
    detail = {
        "severity": alert.severity,
        "label": alert.label,
        "lines": alert.lines,
        "notice": alert.notice,
        "members": alert.members,
        "seen": alert.seen,
        "flapping": alert.flapping,
        "clearing_ms": alert.clearing_ms,
        "notified_ms": alert.notified_ms,
        "event_id": alert.event_id,
    }
    return json.dumps(detail, ensure_ascii=False, separators=(",", ":"))


def _parse(row: AlertRow) -> Alert | None:
    """读不懂的行跳过：一行坏数据不该让其余告警都看不见。"""
    try:
        detail: Mapping[str, Any] = json.loads(row.detail_json)
        return Alert(
            key=row.key,
            rule_id=row.rule_id,
            severity=detail["severity"],
            label=detail["label"],
            lines=tuple(detail["lines"]),
            notice=detail["notice"],
            opened_ms=row.opened_ms,
            last_ms=row.last_ms,
            members=tuple(detail["members"]),
            seen=tuple((name, at_ms) for name, at_ms in detail["seen"]),
            flapping=detail["flapping"],
            clearing_ms=detail["clearing_ms"],
            resolved_ms=row.resolved_ms,
            notified_ms=detail["notified_ms"],
            event_id=detail["event_id"],
        )
    except (ValueError, KeyError, TypeError) as exc:
        _log.error(
            "ops_alert_row_unreadable",
            key=row.key,
            opened_ms=row.opened_ms,
            error=f"{type(exc).__name__}: {exc}",
        )
        return None


def _alerts(rows: Iterable[AlertRow]) -> tuple[Alert, ...]:
    return tuple(alert for row in rows if (alert := _parse(row)) is not None)


def _upsert(session: OrmSession, table: type[OpsBase], keys: dict[str, Any], rest: Any) -> None:
    """先更新、没有命中再插入：第一条就是写语句，不会从读事务升级。"""
    where = [getattr(table, name) == value for name, value in keys.items()]
    result = session.execute(update(table).where(*where).values(**rest))
    if result.rowcount == 0:  # type: ignore[attr-defined]
        session.add(table(**keys, **rest))


class OpsStore:
    """满足 `sentinelkit.DeliveryStore`。"""

    def __init__(self, db: Database, db_url: str) -> None:
        """
        Raises:
            DatabaseError: 连接或建表失败。
        """
        self._db = db
        safe_url = make_url(db_url).render_as_string(hide_password=True)
        try:
            self._engine = _create_engine(db_url)
            OpsBase.metadata.create_all(self._engine)
        except (SQLAlchemyError, OSError) as exc:
            _log.exception("ops_db_init_failed", url=safe_url)
            raise DatabaseError(f"运维告警的表创建失败: {safe_url}") from exc
        self._factory = sessionmaker(self._engine, class_=OrmSession, expire_on_commit=False)

    @contextmanager
    def _write(self) -> Iterator[OrmSession]:
        with self._db.write(), self._factory.begin() as session:
            yield session

    @contextmanager
    def _read(self) -> Iterator[OrmSession]:
        try:
            with self._factory() as session:
                yield session
        except SQLAlchemyError as exc:
            _log.exception("ops_db_read_failed")
            raise DatabaseError("数据库读取失败") from exc

    # ------------------------------------------------------------ 告警
    def save(self, alerts: Iterable[Alert]) -> None:
        with self._write() as session:
            for alert in alerts:
                _upsert(
                    session,
                    AlertRow,
                    {"key": alert.key, "opened_ms": alert.opened_ms},
                    {
                        "rule_id": alert.rule_id,
                        "state": _OPEN if alert.resolved_ms is None else _RESOLVED,
                        "last_ms": alert.last_ms,
                        "resolved_ms": alert.resolved_ms,
                        "detail_json": _dump(alert),
                    },
                )

    def load(self, closed_since_ms: int) -> Book:
        """重启后接着算：没恢复的全部，加上 `closed_since_ms` 之后恢复的（每个键最近一次）。"""
        row = AlertRow
        closed = (
            select(row)
            .where(row.state == _RESOLVED, row.resolved_ms >= closed_since_ms)
            .order_by(row.opened_ms)
        )
        with self._read() as session:
            return Book(
                open={alert.key: alert for alert in self._open(session)},
                closed={alert.key: alert for alert in _alerts(session.scalars(closed))},
            )

    @staticmethod
    def _open(session: OrmSession) -> tuple[Alert, ...]:
        row = AlertRow
        return _alerts(
            session.scalars(select(row).where(row.state == _OPEN).order_by(row.opened_ms))
        )

    def open_alerts(self) -> tuple[Alert, ...]:
        """没恢复的，先发生的在前。"""
        with self._read() as session:
            return self._open(session)

    def recent(self, limit: int) -> tuple[Alert, ...]:
        """最近恢复的 `limit` 件，后发生的在前。"""
        row = AlertRow
        stmt = (
            select(row)
            .where(row.state == _RESOLVED)
            .order_by(row.opened_ms.desc(), row.key)
            .limit(limit)
        )
        with self._read() as session:
            return _alerts(session.scalars(stmt))

    def installed_ms(self, now_ms: int) -> int:
        """第一次启用的时刻；第一次调用时记下 `now_ms`。"""
        with self._read() as session:
            known = session.scalar(select(MarkRow.at_ms).where(MarkRow.name == _INSTALLED))
        if known is not None:
            return known
        with self._write() as session:
            session.add(MarkRow(name=_INSTALLED, at_ms=now_ms))
        return now_ms

    def prune(self, before_ms: int) -> int:
        """删掉早就恢复的告警与早先的投递记录，返回删掉的告警数；没恢复的不动。"""
        with self._write() as session:
            session.execute(delete(DeliveryRow).where(DeliveryRow.ts_ms < before_ms))
            result = session.execute(
                delete(AlertRow).where(
                    AlertRow.state == _RESOLVED, AlertRow.resolved_ms < before_ms
                )
            )
            return int(result.rowcount)  # type: ignore[attr-defined]

    # ------------------------------------------------------------ 投递记录
    def deliveries_for(self, event_ids: Sequence[str]) -> tuple[Delivery, ...]:
        """查不到就当没有：调度器查不了重时会放弃发送，而运维告警宁可重复也不能漏。"""
        row = DeliveryRow
        stmt = select(row).where(row.event_id.in_(event_ids)).order_by(row.event_id, row.channel)
        try:
            with self._read() as session:
                return tuple(
                    Delivery(
                        event_id=r.event_id,
                        channel=r.channel,
                        status=cast(DeliveryStatus, r.status),
                        attempts=r.attempts,
                        ts_ms=r.ts_ms,
                        error=r.error,
                    )
                    for r in session.scalars(stmt)
                )
        except DatabaseError:
            _log.warning("ops_deliveries_unreadable", decision="send_anyway")
            return ()

    def record_delivery(self, delivery: Delivery) -> None:
        with self._write() as session:
            _upsert(
                session,
                DeliveryRow,
                {"event_id": delivery.event_id, "channel": delivery.channel},
                {
                    "status": delivery.status,
                    "attempts": delivery.attempts,
                    "ts_ms": delivery.ts_ms,
                    "error": delivery.error,
                },
            )

    def close(self) -> None:
        self._engine.dispose()
