"""数据库：引擎、打开时的结构迁移（见 `relay.migrate`）、读写事务。

SQLite 文件库用 WAL + busy_timeout，这样管理 CLI（另一个进程）可以在服务运行时安全写入。
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from common.dbaccess import access_context, access_note, is_access_denied, probe_write
from common.logging import get_logger
from relay.migrate import migrate
from relay.repository import Repository

_log = get_logger(__name__)

_SQLITE_BUSY_TIMEOUT_MS: Final = 5000
_WAL_RETRY_S: Final = 0.02
_PRIMARY_CODE_MASK: Final = 0xFF
_MEMORY_NAMES: Final = frozenset({"", ":memory:"})


class DatabaseError(Exception):
    """数据库不可用或操作失败（已记日志）。"""


def _sqlite_pragmas(dbapi_connection: Any, _record: object) -> None:
    """每条新连接：开外键、忙等待。PRAGMA 必须在自动提交模式下执行。"""
    _run_pragmas(
        dbapi_connection,
        "PRAGMA foreign_keys=ON",
        f"PRAGMA busy_timeout={_SQLITE_BUSY_TIMEOUT_MS}",
    )


def _sqlite_wal(dbapi_connection: Any, _record: object) -> None:
    """切到 WAL。库还不是 WAL 时要改文件头，所以只给要写库的用法挂上。

    两个进程同时切同一个旧库时，SQLite 为避免死锁会让其中一个立刻报忙，不理会 `busy_timeout`；
    所以在同样的时限内自己重试。
    """
    deadline = time.monotonic() + _SQLITE_BUSY_TIMEOUT_MS / 1000
    while True:
        try:
            _run_pragmas(dbapi_connection, "PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as exc:
            if not _is_busy(exc) or time.monotonic() >= deadline:
                raise
            _log.debug("db_wal_switch_busy", retry_s=_WAL_RETRY_S)
            time.sleep(_WAL_RETRY_S)


def _is_busy(exc: sqlite3.OperationalError) -> bool:
    return exc.sqlite_errorcode & _PRIMARY_CODE_MASK == sqlite3.SQLITE_BUSY


def _run_pragmas(dbapi_connection: Any, *pragmas: str) -> None:
    previous = dbapi_connection.autocommit
    dbapi_connection.autocommit = True
    cursor = dbapi_connection.cursor()
    try:
        for pragma in pragmas:
            cursor.execute(pragma)
    finally:
        cursor.close()
        dbapi_connection.autocommit = previous


def _create_engine(db_url: str, *, require_write: bool = True) -> Engine:
    url = make_url(db_url)
    if not url.drivername.startswith("sqlite"):
        return create_engine(url)
    if (url.database or "") in _MEMORY_NAMES:
        engine = create_engine(url, poolclass=StaticPool, connect_args={"check_same_thread": False})
    else:
        Path(url.database or "").parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(url)
    event.listen(engine, "connect", _sqlite_pragmas)
    if require_write:
        event.listen(engine, "connect", _sqlite_wal)
    return engine


def _open_engine(db_url: str, *, require_write: bool) -> Engine:
    """建引擎、建表或升级表结构，按需确认写得进；失败时不留打开着的连接。

    要写库的用法在建连接时就切好了 WAL，所以切换总在迁移的事务之外。
    """
    engine = _create_engine(db_url, require_write=require_write)
    try:
        migrate(engine, require_write=require_write)
        if require_write:
            probe_write(engine)
    except BaseException:
        engine.dispose()
        raise
    return engine


class Database:
    """引擎 + 表结构 + 事务边界。业务代码只通过 `read()` / `write()` 拿仓储。"""

    def __init__(self, db_url: str, *, require_write: bool = True) -> None:
        """
        Args:
            require_write: 写不进就当场失败。只读不写的用法（管理 CLI 的列表命令）可以关掉。

        Raises:
            DatabaseError: 连接、建表或升级失败，或要求可写而库文件写不进。
        """
        safe_url = make_url(db_url).render_as_string(hide_password=True)
        try:
            self._engine = _open_engine(db_url, require_write=require_write)
        except (SQLAlchemyError, OSError) as exc:
            _log.exception("db_init_failed", url=safe_url, **access_context(exc, db_url))
            reason = "打不开或不可写" if is_access_denied(exc) else "初始化失败"
            raise DatabaseError(f"数据库{reason}: {safe_url}{access_note(exc)}") from exc
        self._factory = sessionmaker(self._engine, class_=OrmSession, expire_on_commit=False)
        # 进程内的写事务串行执行：
        # 1) 「数会话 → 淘汰 → 建会话」不会被并发登录穿插，设备上限不会被突破；
        # 2) SQLite 的读事务升级为写事务时若别的连接刚提交过会直接报 locked，串行后进程内不会发生。
        self._write_lock = threading.Lock()
        _log.info("db_ready", url=safe_url)

    @contextmanager
    def write(self) -> Iterator[Repository]:
        """读写事务：正常退出提交，异常回滚。

        Raises:
            DatabaseError: 数据库层出错（原异常挂在 `__cause__`）。
        """
        try:
            with self._write_lock, self._factory.begin() as session:
                yield Repository(session)
        except SQLAlchemyError as exc:
            _log.exception("db_write_failed")
            raise DatabaseError("数据库写入失败") from exc

    @contextmanager
    def read(self) -> Iterator[Repository]:
        """只读使用：退出时回滚，不提交任何东西。"""
        try:
            with self._factory() as session:
                yield Repository(session)
        except SQLAlchemyError as exc:
            _log.exception("db_read_failed")
            raise DatabaseError("数据库读取失败") from exc

    def close(self) -> None:
        self._engine.dispose()
