"""建引擎：SQLite 文件库开 WAL、设忙等待；内存库用单连接池（测试用，可跨线程）。"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.pool import StaticPool

from common.logging import get_logger
from market.storage import StorageError
from market.storage.migrate import migrate

__all__ = ["create_db_engine"]

_log = get_logger(__name__)
_MEMORY: Final = ":memory:"
_BUSY_TIMEOUT_MS: Final = 5000
_FILE_PRAGMAS: Final = (
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=NORMAL",
    f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}",
)


def _apply_file_pragmas(dbapi_connection: object, _record: object) -> None:
    cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
    try:
        for pragma in _FILE_PRAGMAS:
            cursor.execute(pragma)
    finally:
        cursor.close()


def _migrate_or_dispose(engine: Engine) -> None:
    """升级表结构；失败（含被拒绝、被中断）时先把连接池关掉再上抛，不留打开着的连接。

    留着的连接会一直持有共享锁，挡住下一次升级（升级要求独占，见 `migrate`）。
    """
    try:
        migrate(engine)
    except BaseException:
        engine.dispose()
        raise


def create_db_engine(url: str) -> Engine:
    """建引擎并把表结构升到当前版本（`migrate`：旧库只增不删）。

    SQLite 文件库先建好父目录并打开 WAL。

    Raises:
        StorageError: URL 非法或数据库打不开；库的版本比代码新；或版本落后、但还有别的进程开着它。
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
                event.listen(engine, "connect", _apply_file_pragmas)
        _migrate_or_dispose(engine)
    except (SQLAlchemyError, ArgumentError, OSError) as exc:
        _log.exception("db_engine_failed", error=type(exc).__name__)
        raise StorageError(f"数据库初始化失败: {type(exc).__name__}: {exc}") from exc
    _log.info("db_ready", backend=backend, database=database, wal=not in_memory)
    return engine
