"""打开 `squeeze.db`：外键约束、切 WAL、建表或升级表结构、确认写得进。"""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Final

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from common.dbaccess import access_context, access_note, probe_write
from common.logging import get_logger
from squeeze.storage.errors import StorageError
from squeeze.storage.migrate import migrate

__all__ = ["create_db_engine"]

_log = get_logger(__name__)
_SQLITE: Final = "sqlite"
_WAL_SWITCH_TIMEOUT_S: Final = 5.0
_WAL_RETRY_S: Final = 0.02
_PRIMARY_CODE_MASK: Final = 0xFF


def _enable_sqlite_foreign_keys(dbapi_connection: object, _record: object) -> None:
    cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def _enable_wal(engine: Engine) -> None:
    """切到 WAL（写进文件头，长期有效）；这条语句不能在事务里执行，所以走驱动的原始连接。

    WAL 库的每条连接空闲时也占着共享锁，恢复脚本才看得出服务还开着库。
    两个进程同时切同一个旧库时，SQLite 为避免死锁会让其中一个立刻报忙、不去等锁，所以自己限时重试。
    """
    deadline = time.monotonic() + _WAL_SWITCH_TIMEOUT_S
    while True:
        try:
            with closing(engine.raw_connection()) as raw, closing(raw.cursor()) as cursor:
                cursor.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as exc:
            if not _is_busy(exc) or time.monotonic() >= deadline:
                raise
            _log.debug("db_wal_switch_busy", retry_s=_WAL_RETRY_S)
            time.sleep(_WAL_RETRY_S)


def _is_busy(exc: sqlite3.OperationalError) -> bool:
    return exc.sqlite_errorcode & _PRIMARY_CODE_MASK == sqlite3.SQLITE_BUSY


def _prepare_or_dispose(engine: Engine) -> None:
    """切 WAL、建表或升级表结构，并确认写得进；失败时不留打开着的连接。"""
    try:
        if engine.dialect.name == _SQLITE:
            _enable_wal(engine)  # 必须在迁移之前：迁移整个在一个事务里，事务里切不了日志模式
        migrate(engine)
        probe_write(engine)
    except BaseException:
        engine.dispose()
        raise


def create_db_engine(url: str) -> Engine:
    """建引擎并建表 / 升级表结构；SQLite 文件库会先建好父目录并打开外键约束。

    本服务没有只读的用法：库写不进就什么都发布不了，所以一律当场失败。

    Raises:
        StorageError: URL 非法、数据库打不开或写不进、升级失败，或库的表结构版本比代码新。
    """
    try:
        parsed = make_url(url)
        is_sqlite = parsed.get_backend_name() == _SQLITE
        if is_sqlite and parsed.database and parsed.database != ":memory:":
            Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(parsed)
        if is_sqlite:
            event.listen(engine, "connect", _enable_sqlite_foreign_keys)
        _prepare_or_dispose(engine)
    except (SQLAlchemyError, sqlite3.Error, OSError) as exc:  # 切 WAL 走原始连接，报的是驱动异常
        kind = type(exc).__name__
        _log.exception("db_engine_failed", error=kind, **access_context(exc, url))
        raise StorageError(f"数据库初始化失败{access_note(exc)}: {kind}: {exc}") from exc
    _log.info("db_ready", backend=parsed.get_backend_name(), database=parsed.database)
    return engine
