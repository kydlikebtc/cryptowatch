"""打开 `chain.db`：文件库用 WAL 并设忙等待；内存库用单连接（测试用，可跨线程）。

事务由 SQLAlchemy 显式开始：标准库 sqlite3 的旧事务模式不会在 `CREATE TABLE` 之前开事务，建表语句
各自立即生效，迁移做到一半被打断就留下半套表。这里关掉驱动的自动开始，改由 `begin` 事件发出。

关库时留下 `-wal` 与 `-shm`（见 `common.sqlitewal`）：行情服务从只读挂载里读 `chain.db`，少了这两个
文件，本服务一停它就打不开。
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Final

from sqlalchemy import Connection, Engine, create_engine, event, inspect
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import StaticPool

from chain.errors import StorageError
from chain.storage.db import BEGIN_OPTION, Db
from common.dbaccess import access_context, access_note, probe_write
from common.logging import get_logger
from common.sqlitewal import checkpoint, keep_wal_files

__all__ = ["open_db"]

_log = get_logger(__name__)
_SQLITE: Final = "sqlite"
_MEMORY_NAMES: Final = (None, "", ":memory:")
_CONNECT_PRAGMAS: Final = ("PRAGMA busy_timeout=5000", "PRAGMA synchronous=NORMAL")
_WAL_SWITCH_TIMEOUT_S: Final = 5.0
"""切 WAL 时最多等别的连接多久，与 `busy_timeout` 一致。"""
_WAL_RETRY_S: Final = 0.02
_PRIMARY_CODE_MASK: Final = 0xFF
_MARKET_ONLY_TABLE: Final = "bars_1m"
"""行情库才有的表。`CHAIN_DB_URL` 误填成行情库时靠它认出来，绝不往里建表。"""


def _on_connect(dbapi_connection: Any, _record: object) -> None:
    dbapi_connection.isolation_level = None  # 事务由下面的 begin 事件开始，驱动不再插手
    cursor = dbapi_connection.cursor()
    try:
        for pragma in _CONNECT_PRAGMAS:
            cursor.execute(pragma)
    finally:
        cursor.close()


def _on_begin(conn: Connection) -> None:
    conn.exec_driver_sql(conn.get_execution_options().get(BEGIN_OPTION, "BEGIN"))


def _enable_wal(engine: Engine) -> None:
    """切到 WAL（写进文件头，长期有效）；这条语句不能在事务里执行，所以走原始连接。

    别的连接正攥着写锁（例如另一个进程也在切同一个新库）时，SQLite 为避免死锁会立刻报忙，不理会
    `busy_timeout`，所以在同样的时限内自己重试；库已经是 WAL 时这条语句什么都不做。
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
            _log.debug("db_wal_switch_busy", database=engine.url.database, retry_s=_WAL_RETRY_S)
            time.sleep(_WAL_RETRY_S)


def _is_busy(exc: sqlite3.OperationalError) -> bool:
    return exc.sqlite_errorcode & _PRIMARY_CODE_MASK == sqlite3.SQLITE_BUSY


def _refuse_market_db(engine: Engine) -> None:
    with engine.connect() as conn:
        if _MARKET_ONLY_TABLE in inspect(conn).get_table_names():
            _log.error("chain_db_is_market_db", table=_MARKET_ONLY_TABLE)
            raise StorageError("CHAIN_DB_URL 指向了行情库：本服务只许只读它，请换一个文件")


def _prepare(engine: Engine, *, in_memory: bool, require_write: bool) -> None:
    event.listen(engine, "connect", _on_connect)
    event.listen(engine, "begin", _on_begin)
    if not in_memory:
        keep_wal_files(engine, fold_on_close=require_write)
    try:
        _refuse_market_db(engine)
        if require_write:  # 切到 WAL、检查点也要写文件，只读的用途都不做
            if not in_memory:
                _enable_wal(engine)
            probe_write(engine)
            checkpoint(engine, reason="startup")  # 上次被强杀、或关库时合并不完留下的，趁启动收一次
    except Exception:
        engine.dispose()  # 失败时不留打开着的连接
        raise


def open_db(db_url: str, *, require_write: bool = True) -> Db:
    """建引擎并验证库能用；**不建表**（见 `chain.storage.migrate`）。文件库先建好父目录。

    Args:
        require_write: 写不进就当场失败，免得服务空转、探活却报正常。只查不写的命令可以关掉。

    Raises:
        StorageError: URL 非法、不是 SQLite、路径或文件不可写、文件损坏、或误指行情库。
    """
    try:
        url = make_url(db_url)
        if url.get_backend_name() != _SQLITE:
            raise StorageError(f"chain.db 只支持 SQLite，收到的是 {url.get_backend_name()}")
        in_memory = url.database in _MEMORY_NAMES
        if in_memory:
            engine = create_engine(
                url, poolclass=StaticPool, connect_args={"check_same_thread": False}
            )
        else:
            Path(str(url.database)).parent.mkdir(parents=True, exist_ok=True)
            engine = create_engine(url)
        _prepare(engine, in_memory=in_memory, require_write=require_write)
    except (SQLAlchemyError, sqlite3.Error, OSError) as exc:
        kind = type(exc).__name__
        _log.exception("chain_db_open_failed", error=kind, **access_context(exc, db_url))
        raise StorageError(f"chain.db 打不开或不可写{access_note(exc)}: {kind}: {exc}") from exc
    _log.info("chain_db_opened", database=url.database, wal=not in_memory,
              require_write=require_write)  # fmt: skip
    return Db(engine, single_connection=in_memory)
