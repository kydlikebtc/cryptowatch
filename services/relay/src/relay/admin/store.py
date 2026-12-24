"""管理后台的数据访问：自己的两张表可读写，中继的 `login_audit` 只读。

用的是和登录库同一个文件上的另一个引擎，所以要求 `RELAY_DB_URL` 是文件库（或服务器库），
内存库在这里看不到登录审计。

写入一律借用 `Database.write()` 的进程内写锁：登录事务是「先读后写」，如果别的连接在它中间
提交过，SQLite 会直接报 locked 而不是等待。共用一把锁，后台的写入就不可能把用户的登录挤掉。
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy import case, func, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import sessionmaker

from common.logging import get_logger
from relay.admin.tables import AdminAuditRow, AdminBase, RuleVersionRow
from relay.db import Database, DatabaseError, _create_engine
from relay.models import LoginAuditEntry, LoginResult
from relay.tables import AuditRow

__all__ = ["AdminAction", "AdminStore", "SeenVersion"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class AdminAction:
    id: int
    at: int
    action: str
    target: str
    detail: Mapping[str, Any]
    ip: str


@dataclass(frozen=True, slots=True)
class SeenVersion:
    block: str
    key: str
    version: str
    first_seen_ms: int
    last_seen_ms: int


def _dump(detail: Mapping[str, Any]) -> str:
    return json.dumps(detail, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _action(row: AdminAuditRow) -> AdminAction:
    return AdminAction(
        id=row.id,
        at=row.at,
        action=row.action,
        target=row.target,
        detail=json.loads(row.detail_json),
        ip=row.ip,
    )


def _login(row: AuditRow) -> LoginAuditEntry:
    return LoginAuditEntry(
        id=row.id,
        code_id=row.code_id,
        ip=row.ip,
        user_agent=row.user_agent,
        result=LoginResult(row.result),
        at=row.at,
        session_id=row.session_id,
        evicted=row.evicted,
    )


class AdminStore:
    def __init__(self, db: Database, db_url: str) -> None:
        """
        Raises:
            DatabaseError: 连接或建表失败。
        """
        self._db = db
        safe_url = make_url(db_url).render_as_string(hide_password=True)
        try:
            self._engine = _create_engine(db_url)
            AdminBase.metadata.create_all(self._engine)
        except (SQLAlchemyError, OSError) as exc:
            _log.exception("admin_db_init_failed", url=safe_url)
            raise DatabaseError(f"管理后台的表创建失败: {safe_url}") from exc
        self._factory = sessionmaker(self._engine, class_=OrmSession, expire_on_commit=False)

    @contextmanager
    def _write(self) -> Iterator[OrmSession]:
        """外层只为拿写锁（它自己不执行语句，也就不占连接）；数据库错误由它转成 DatabaseError。"""
        with self._db.write(), self._factory.begin() as session:
            yield session

    @contextmanager
    def _read(self) -> Iterator[OrmSession]:
        try:
            with self._factory() as session:
                yield session
        except SQLAlchemyError as exc:
            _log.exception("admin_db_read_failed")
            raise DatabaseError("数据库读取失败") from exc

    # ------------------------------------------------------------ 管理操作审计
    def begin_action(
        self, action: str, target: str, detail: Mapping[str, Any], ip: str, now_ms: int
    ) -> int:
        """写一行审计，返回它的 id。"""
        with self._write() as session:
            row = AdminAuditRow(
                at=now_ms, action=action, target=target, detail_json=_dump(detail), ip=ip
            )
            session.add(row)
            session.flush()
            return row.id

    def finish_action(self, action_id: int, detail: Mapping[str, Any]) -> None:
        with self._write() as session:
            session.execute(
                update(AdminAuditRow)
                .where(AdminAuditRow.id == action_id)
                .values(detail_json=_dump(detail))
            )

    def list_actions(self, limit: int) -> tuple[AdminAction, ...]:
        """最近的 `limit` 条，新的在前。"""
        stmt = select(AdminAuditRow).order_by(AdminAuditRow.id.desc()).limit(limit)
        with self._read() as session:
            return tuple(_action(row) for row in session.scalars(stmt))

    # ------------------------------------------------------------ 规则版本
    def touch_versions(self, block: str, versions: Sequence[tuple[str, str]], seen_ms: int) -> None:
        """记一次「这个块带着这些版本出现过」。首次时刻不会改，最近时刻只会变大。"""
        row = RuleVersionRow
        later = case((row.last_seen_ms < seen_ms, seen_ms), else_=row.last_seen_ms)
        with self._write() as session:
            for key, version in versions:
                # 先更新、没有命中再插入：事务的第一条就是写语句，不会从读事务升级。
                result = session.execute(
                    update(row)
                    .where(row.block == block, row.key == key, row.version == version)
                    .values(last_seen_ms=later)
                )
                if result.rowcount == 0:  # type: ignore[attr-defined]
                    session.add(
                        row(
                            block=block,
                            key=key,
                            version=version,
                            first_seen_ms=seen_ms,
                            last_seen_ms=seen_ms,
                        )
                    )

    def list_versions(self) -> tuple[SeenVersion, ...]:
        row = RuleVersionRow
        stmt = select(row).order_by(row.block, row.key, row.first_seen_ms.desc(), row.version)
        with self._read() as session:
            return tuple(
                SeenVersion(r.block, r.key, r.version, r.first_seen_ms, r.last_seen_ms)
                for r in session.scalars(stmt)
            )

    # ------------------------------------------------------------ 登录审计（只读）
    def recent_logins(self, since_ms: int, limit: int) -> tuple[int, tuple[LoginAuditEntry, ...]]:
        """（区间内总条数, 最近的 `limit` 条，新的在前）。

        仓储里现成的 `list_audit` 会把 30 天的行全部读进内存，被刷登录时可能有上百万行。
        """
        within = AuditRow.at >= since_ms
        rows = select(AuditRow).where(within).order_by(AuditRow.id.desc()).limit(limit)
        with self._read() as session:
            total = session.scalar(select(func.count()).select_from(AuditRow).where(within)) or 0
            return total, tuple(_login(row) for row in session.scalars(rows))

    def login_sources(self, since_ms: int) -> tuple[tuple[int, str], ...]:
        """区间内登录成功过的（订阅码 id, IP），已去重。"""
        stmt = (
            select(AuditRow.code_id, AuditRow.ip)
            .where(
                AuditRow.at >= since_ms,
                AuditRow.result == LoginResult.SUCCESS.value,
                AuditRow.code_id.is_not(None),
            )
            .distinct()
        )
        with self._read() as session:
            rows = session.execute(stmt).all()
        return tuple((code_id, ip) for code_id, ip in rows if code_id is not None)

    def close(self) -> None:
        self._engine.dispose()
