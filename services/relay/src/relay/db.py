"""数据库：表定义、引擎、读写事务。

SQLite 文件库用 WAL + busy_timeout，这样管理 CLI（另一个进程）可以在服务运行时安全写入。
"""

from __future__ import annotations

import threading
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

from common.logging import get_logger
from relay.repository import Repository
from relay.tables import Base

_log = get_logger(__name__)

_SQLITE_BUSY_TIMEOUT_MS: Final = 5000
_MEMORY_NAMES: Final = frozenset({"", ":memory:"})


class DatabaseError(Exception):
    """数据库不可用或操作失败（已记日志）。"""


def _sqlite_pragmas(dbapi_connection: Any, _record: object) -> None:
    """每条新连接：开外键、WAL、忙等待。PRAGMA 必须在自动提交模式下执行。"""
    previous = dbapi_connection.autocommit
    dbapi_connection.autocommit = True
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute(f"PRAGMA busy_timeout={_SQLITE_BUSY_TIMEOUT_MS}")
    finally:
        cursor.close()
        dbapi_connection.autocommit = previous


def _create_engine(db_url: str) -> Engine:
    url = make_url(db_url)
    if not url.drivername.startswith("sqlite"):
        return create_engine(url)
    if (url.database or "") in _MEMORY_NAMES:
        engine = create_engine(url, poolclass=StaticPool, connect_args={"check_same_thread": False})
    else:
        Path(url.database or "").parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(url)
    event.listen(engine, "connect", _sqlite_pragmas)
    return engine


class Database:
    """引擎 + 建表 + 事务边界。业务代码只通过 `read()` / `write()` 拿仓储。"""

    def __init__(self, db_url: str) -> None:
        """
        Raises:
            DatabaseError: 连接或建表失败。
        """
        safe_url = make_url(db_url).render_as_string(hide_password=True)
        try:
            self._engine = _create_engine(db_url)
            Base.metadata.create_all(self._engine)
        except (SQLAlchemyError, OSError) as exc:
            _log.exception("db_init_failed", url=safe_url)
            raise DatabaseError(f"数据库初始化失败: {safe_url}") from exc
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
