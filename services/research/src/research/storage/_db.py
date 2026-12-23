"""仓储的公共底座：短事务、批量 upsert、把驱动异常统一转成 `StorageError`。"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final, cast

from sqlalchemy import Connection, Engine, Table
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError

from common.logging import get_logger
from research.errors import StorageError
from research.storage.models import Base

__all__ = ["Db", "table_of", "upsert"]

_log = get_logger(__name__)
_CHUNK_ROWS: Final = 5000
"""一次 executemany 的行数上限，只为控制单条语句的内存。"""


def table_of(model: type[Base]) -> Table:
    """模型对应的 Core 表（批量写入与区间读取都用 Core，不走 ORM 会话）。"""
    return cast("Table", model.__table__)


class Db:
    """引擎的薄封装。命令行单线程使用，不加锁。"""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def write[T](self, op: str, fn: Callable[[Connection], T]) -> T:
        """在一个事务里执行；失败回滚并抛 `StorageError`。"""
        try:
            with self._engine.begin() as conn:
                return fn(conn)
        except SQLAlchemyError as exc:
            _log.exception("db_write_failed", op=op, error=type(exc).__name__)
            raise StorageError(f"写研究库失败（{op}）: {type(exc).__name__}") from exc

    def read[T](self, op: str, fn: Callable[[Connection], T]) -> T:
        """执行只读查询；失败抛 `StorageError`。"""
        try:
            with self._engine.connect() as conn:
                return fn(conn)
        except SQLAlchemyError as exc:
            _log.exception("db_read_failed", op=op, error=type(exc).__name__)
            raise StorageError(f"读研究库失败（{op}）: {type(exc).__name__}") from exc


def upsert(conn: Connection, table: Table, rows: Sequence[Mapping[str, Any]]) -> int:
    """按主键写入，已有行以新值覆盖；同一批里主键重复时以后出现的为准。返回写入行数。"""
    if not rows:
        return 0
    keys = [column.name for column in table.primary_key]
    deduped = list({tuple(row[name] for name in keys): row for row in rows}.values())
    stmt = sqlite_insert(table)
    updates = {c.name: stmt.excluded[c.name] for c in table.columns if not c.primary_key}
    stmt = stmt.on_conflict_do_update(index_elements=keys, set_=updates)
    for start in range(0, len(deduped), _CHUNK_ROWS):
        conn.execute(stmt, deduped[start : start + _CHUNK_ROWS])
    return len(deduped)
