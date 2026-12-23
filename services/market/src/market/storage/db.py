"""数据库访问的公共底座：短事务、跨线程互斥、统一把驱动异常转成 `StorageError`、批量 upsert。"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from sqlalchemy import Connection, Engine, Table
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError

from common.logging import get_logger
from market.storage import StorageError

__all__ = ["UPSERT_CHUNK_ROWS", "Db", "upsert"]

_log = get_logger(__name__)
UPSERT_CHUNK_ROWS: Final = 5000
"""一次 executemany 的行数上限（回补一天 1440 行，远低于它；只为控制单事务内存）。"""


class Db:
    """引擎的薄封装。

    运行时会把计算丢到工作线程里读库，同时事件循环线程在落成交流桶；内存库（测试）只有一个
    连接，所以所有操作用一把可重入锁串行化。库操作都是毫秒级，串行不成瓶颈。
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._lock = threading.RLock()

    def write[T](self, op: str, fn: Callable[[Connection], T]) -> T:
        """在一个事务里执行写操作；失败回滚并抛 `StorageError`。"""
        try:
            with self._lock, self._engine.begin() as conn:
                return fn(conn)
        except SQLAlchemyError as exc:
            _log.exception("db_write_failed", op=op, error=type(exc).__name__)
            raise StorageError(f"写库失败（{op}）: {type(exc).__name__}") from exc

    def read[T](self, op: str, fn: Callable[[Connection], T]) -> T:
        """执行只读查询；失败抛 `StorageError`。"""
        try:
            with self._lock, self._engine.connect() as conn:
                return fn(conn)
        except SQLAlchemyError as exc:
            _log.exception("db_read_failed", op=op, error=type(exc).__name__)
            raise StorageError(f"读库失败（{op}）: {type(exc).__name__}") from exc

    def dispose(self) -> None:
        with self._lock:
            self._engine.dispose()


def upsert(conn: Connection, table: Table, rows: Sequence[Mapping[str, Any]]) -> int:
    """按主键批量 upsert（`INSERT … ON CONFLICT DO UPDATE`），返回写入行数。

    同一批里主键重复时以后出现的为准（先在内存里去重，避免依赖驱动的执行顺序）。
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
