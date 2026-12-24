"""管理后台自己的两张表。登录审计等中继的表经 `relay.repository` 读，不在这里。

用的是和登录库同一个文件上的另一个引擎，所以要求 `RELAY_DB_URL` 是文件库（或服务器库），
内存库上这两张表就和登录库分开了。命令行的改动也经这里写审计，没启用过后台的库会补建这两张表。

写入一律借用 `Database.write()` 的进程内写锁：登录事务是「先读后写」，如果别的连接在它中间
提交过，SQLite 会直接报 locked 而不是等待。共用一把锁，后台的写入就不可能把用户的登录挤掉。
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy import case, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import sessionmaker

from common.logging import get_logger
from relay.admin.tables import AdminAuditRow, AdminBase, RuleVersionRow
from relay.db import Database, DatabaseError, _create_engine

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

    def close(self) -> None:
        self._engine.dispose()
