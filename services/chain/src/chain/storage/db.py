"""数据库访问的公共底座：短事务、进程内互斥、驱动异常统一转成 `StorageError`、批量写入。"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import Any, Final

from sqlalchemy import Connection, Engine, Table
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError

from chain.errors import StorageError
from common.logging import get_logger

__all__ = ["BEGIN_OPTION", "UPSERT_CHUNK_ROWS", "Db", "insert_new", "upsert"]

_log = get_logger(__name__)
UPSERT_CHUNK_ROWS: Final = 5000
"""一次 executemany 的行数上限，只为控制单次参数占用的内存；分块仍在同一个事务里。"""
BEGIN_OPTION: Final = "chain_begin"
"""连接的执行选项名：开事务时用哪条语句，缺省 `BEGIN`（见 `chain.storage.engine`）。"""


class Db:
    """引擎的薄封装。

    写操作在进程内串行，并以 `BEGIN IMMEDIATE` 开事务：一开始就拿写锁，拿不到按忙等待排队，
    不会在事务中途才发现快照过期。文件库是 WAL 模式，读不等写；内存库（测试用）只有一个连接，
    读写共用同一把锁。
    """

    def __init__(self, engine: Engine, *, single_connection: bool) -> None:
        self._engine = engine
        self._writer = engine.execution_options(**{BEGIN_OPTION: "BEGIN IMMEDIATE"})
        self._single_connection = single_connection
        self._lock = threading.RLock()
        self._read_lock: AbstractContextManager[Any] = (
            self._lock if single_connection else nullcontext()
        )

    @property
    def path(self) -> Path | None:
        """库文件；内存库为 None。"""
        name = self._engine.url.database
        return None if self._single_connection or name is None else Path(name)

    def write[T](self, op: str, fn: Callable[[Connection], T]) -> T:
        """在一个事务里执行写操作；失败整体回滚并抛 `StorageError`。"""
        try:
            with self._lock, self._writer.begin() as conn:
                return fn(conn)
        except SQLAlchemyError as exc:
            raise _storage_error("写库", op, exc) from exc

    def read[T](self, op: str, fn: Callable[[Connection], T]) -> T:
        """在一个只读快照里执行查询；失败抛 `StorageError`。"""
        try:
            with self._read_lock, self._engine.connect() as conn:
                return fn(conn)
        except SQLAlchemyError as exc:
            raise _storage_error("读库", op, exc) from exc

    def dispose(self) -> None:
        """关闭连接池，可重复调用。"""
        with self._lock:
            self._engine.dispose()


def _storage_error(action: str, op: str, exc: SQLAlchemyError) -> StorageError:
    detail = str(getattr(exc, "orig", None) or exc)
    _log.exception("chain_db_failed", action=action, op=op, error=type(exc).__name__, detail=detail)
    return StorageError(f"{action}失败（{op}）: {type(exc).__name__}: {detail}")


def upsert(conn: Connection, table: Table, rows: Sequence[Mapping[str, Any]]) -> int:
    """按主键批量写入，已有的行整行覆盖；返回写入的行数。

    同一批里主键重复时以后出现的为准，行数按去重后算。
    """
    if not rows:
        return 0
    key_names = [column.name for column in table.primary_key]
    deduped = list({tuple(row[name] for name in key_names): row for row in rows}.values())
    stmt = sqlite_insert(table)
    updates = {c.name: stmt.excluded[c.name] for c in table.columns if not c.primary_key}
    stmt = stmt.on_conflict_do_update(index_elements=key_names, set_=updates)
    for start in range(0, len(deduped), UPSERT_CHUNK_ROWS):
        conn.execute(stmt, deduped[start : start + UPSERT_CHUNK_ROWS])
    return len(deduped)


def insert_new(conn: Connection, table: Table, rows: Sequence[Mapping[str, Any]]) -> int:
    """只写主键还不存在的行，已有的原样保留；返回**新写入**的行数。"""
    stmt = sqlite_insert(table).on_conflict_do_nothing()
    inserted = 0
    for start in range(0, len(rows), UPSERT_CHUNK_ROWS):
        inserted += int(conn.execute(stmt, rows[start : start + UPSERT_CHUNK_ROWS]).rowcount)
    return inserted
