"""建引擎：SQLite 文件库开 WAL、设忙等待；内存库用单连接池（测试用，可跨线程）。

关库时留下 `-wal` 与 `-shm`（见 `common.sqlitewal`）：链上服务从只读挂载里读行情库，这两个文件没了，
行情服务一停它就打不开。全部写库的命令都从这里建引擎，所以只在这一处处理。
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.pool import StaticPool

from common.dbaccess import access_context, access_note, probe_write
from common.logging import get_logger
from common.sqlitewal import checkpoint, keep_wal_files
from market.storage import StorageError
from market.storage.migrate import migrate

__all__ = ["create_db_engine"]

_log = get_logger(__name__)
_MEMORY: Final = ":memory:"
_BUSY_TIMEOUT_MS: Final = 5000
_WAL_RETRY_S: Final = 0.02
_PRIMARY_CODE_MASK: Final = 0xFF
_FILE_PRAGMAS: Final = (
    "PRAGMA synchronous=NORMAL",
    f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}",
)


def _run_pragmas(dbapi_connection: object, pragmas: Sequence[str]) -> None:
    cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
    try:
        for pragma in pragmas:
            cursor.execute(pragma)
    finally:
        cursor.close()


def _is_busy(exc: sqlite3.OperationalError) -> bool:
    return exc.sqlite_errorcode & _PRIMARY_CODE_MASK == sqlite3.SQLITE_BUSY


def _enable_wal(dbapi_connection: object) -> None:
    """切到 WAL（写进文件头，长期有效）。

    两个进程同时切同一个还不是 WAL 的库时，SQLite 为避免死锁会让其中一个立刻报忙，不理会忙等待；
    所以在同样的时限内自己重试。
    """
    deadline = time.monotonic() + _BUSY_TIMEOUT_MS / 1000
    while True:
        try:
            _run_pragmas(dbapi_connection, ("PRAGMA journal_mode=WAL",))
            return
        except sqlite3.OperationalError as exc:
            if not _is_busy(exc) or time.monotonic() >= deadline:
                raise
            _log.debug("db_wal_switch_busy", retry_s=_WAL_RETRY_S)
            time.sleep(_WAL_RETRY_S)


def _apply_file_pragmas(dbapi_connection: object, _record: object) -> None:
    _enable_wal(dbapi_connection)
    _run_pragmas(dbapi_connection, _FILE_PRAGMAS)


def _apply_reader_pragmas(dbapi_connection: object, _record: object) -> None:
    """切到 WAL 要改文件头，只读的用途不做；库本来是 WAL 的话照样按 WAL 读。"""
    _run_pragmas(dbapi_connection, _FILE_PRAGMAS)


def _prepare_or_dispose(engine: Engine, *, require_write: bool) -> None:
    """按需确认写得进，再升级表结构；失败（含被拒绝、被中断）时先关掉连接池再上抛。

    留着的连接会一直持有共享锁，挡住下一次升级（升级要求独占，见 `migrate`）。
    """
    try:
        if require_write:
            probe_write(engine)
        migrate(engine)
    except BaseException:
        engine.dispose()
        raise


def create_db_engine(url: str, *, require_write: bool = True) -> Engine:
    """建引擎并把表结构升到当前版本（`migrate`：旧库只增不删）。

    SQLite 文件库先建好父目录并打开 WAL。

    Args:
        require_write: 写不进就当场失败，免得服务空转。只读不写的命令可以关掉。

    Raises:
        StorageError: URL 非法或数据库打不开；要求可写而库文件写不进；库的版本比代码新；
            或版本落后、但还有别的进程开着它。
    """
    try:
        parsed = make_url(url)
        backend = parsed.get_backend_name()
        database = parsed.database
        in_memory = backend == "sqlite" and database in (None, "", _MEMORY)
        if in_memory:
            engine = create_engine(
                parsed, poolclass=StaticPool, connect_args={"check_same_thread": False}
            )
        else:
            if backend == "sqlite" and database:
                Path(database).parent.mkdir(parents=True, exist_ok=True)
            engine = create_engine(parsed)
            if backend == "sqlite":
                pragmas = _apply_file_pragmas if require_write else _apply_reader_pragmas
                event.listen(engine, "connect", pragmas)
                keep_wal_files(engine, fold_on_close=require_write)
        _prepare_or_dispose(engine, require_write=require_write)
        if require_write:  # 上次被强杀、或关库时合并不完留下的，趁启动收一次
            checkpoint(engine, reason="startup")
    except (SQLAlchemyError, ArgumentError, sqlite3.Error, OSError) as exc:
        kind = type(exc).__name__
        _log.exception("db_engine_failed", error=kind, **access_context(exc, url))
        raise StorageError(f"数据库初始化失败{access_note(exc)}: {kind}: {exc}") from exc
    _log.info("db_ready", backend=backend, database=database, wal=not in_memory,
              require_write=require_write)  # fmt: skip
    return engine
