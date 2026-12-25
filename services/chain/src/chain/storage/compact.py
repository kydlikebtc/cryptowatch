"""整库层面的动作：独占打开、查磁盘余量、把删掉的空间还给系统（`VACUUM`）。

`VACUUM` 期间别人写不进来，所以只在能独占整个库时做：服务刚起、还没有别的进程连着的那一刻。
做不成（被占用、磁盘不够、写失败）只告警，留着标记等下次启动再来——库照常能用，只是文件没变小。
"""

from __future__ import annotations

import shutil
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Final

from sqlalchemy import Connection

from chain.storage.db import Db
from common.logging import get_logger

__all__ = [
    "MARGIN_BYTES",
    "exclusive",
    "free_disk_bytes",
    "is_busy",
    "reclaim_is_due",
    "reclaim_space",
    "request_reclaim",
    "used_bytes",
]

_log = get_logger(__name__)
_PRIMARY_CODE_MASK: Final = 0xFF
_DUE_KEY: Final = "storage.reclaim_due"
"""`kv_meta` 里的标记：刚删掉过大量数据，下次能独占时要 `VACUUM`。"""
_WORTH_BYTES: Final = 16 * 1024 * 1024
"""空出来的不到这么多就不值得重写整个库。"""
VACUUM_FACTOR: Final = 2
"""`VACUUM` 另外要占的磁盘是新库的几倍：临时文件一份、WAL 一份（真实库实测 1.99）。"""
MARGIN_BYTES: Final = 256 * 1024 * 1024
"""留给系统与别的进程的余量。"""


def is_busy(exc: sqlite3.Error) -> bool:
    """别的连接占着库。"""
    return getattr(exc, "sqlite_errorcode", 0) & _PRIMARY_CODE_MASK == sqlite3.SQLITE_BUSY


@contextmanager
def exclusive(path: Path) -> Iterator[sqlite3.Connection]:
    """独占打开；退出时放开。

    WAL 库的每个连接用过一次就一直持有共享锁，所以拿得到独占锁，就说明没有别的连接开着它，
    哪怕只是空闲着。不等待：要不要重试由调用方决定。

    Raises:
        sqlite3.OperationalError: 还有别的连接（`is_busy` 为真），或文件打不开。
    """
    with closing(sqlite3.connect(path, timeout=0, isolation_level=None)) as raw:
        raw.execute("PRAGMA locking_mode = EXCLUSIVE").close()
        raw.execute("BEGIN EXCLUSIVE").close()
        raw.execute("COMMIT").close()
        yield raw


def free_disk_bytes(path: Path) -> int:
    """库文件所在磁盘的可用空间。"""
    return shutil.disk_usage(path.parent).free


def used_bytes(conn: Connection) -> tuple[int, int]:
    """库里（有内容的字节数，已经空出来、还占着文件的字节数）。"""
    pages, free, size = (
        int(conn.exec_driver_sql(f"PRAGMA {name}").scalar_one())
        for name in ("page_count", "freelist_count", "page_size")
    )
    return (pages - free) * size, free * size


def request_reclaim(conn: Connection) -> None:
    """记下「该收回空间了」；与删数据放在同一个事务里，中断也不会忘。"""
    conn.exec_driver_sql("INSERT OR REPLACE INTO kv_meta (key, value) VALUES (?, '1')", (_DUE_KEY,))


def reclaim_is_due(conn: Connection) -> bool:
    """有没有还没做完的收回空间。"""
    found = conn.exec_driver_sql("SELECT 1 FROM kv_meta WHERE key = ?", (_DUE_KEY,))
    return found.first() is not None


def reclaim_space(db: Db) -> bool:
    """标记在就 `VACUUM`，做完清掉标记；返回文件有没有变小。做不成只告警，不抛异常。"""
    due, (used, idle) = db.read("space", lambda conn: (reclaim_is_due(conn), used_bytes(conn)))
    if not due:
        return False
    path = db.path
    if path is None or idle < _WORTH_BYTES:
        _clear(db)
        return False
    need, free = used * VACUUM_FACTOR + MARGIN_BYTES, free_disk_bytes(path)
    if free < need:
        _log.warning("chain_db_reclaim_postponed", reason="disk", need_bytes=need,
                     free_bytes=free, idle_bytes=idle)  # fmt: skip
        return False
    started_s = time.monotonic()
    before = path.stat().st_size
    db.dispose()  # 自己的连接池也算「别的连接」
    try:
        with exclusive(path) as raw:
            _vacuum(raw, path.parent)
    except sqlite3.Error as exc:
        reason = "busy" if is_busy(exc) else str(exc)
        _log.warning("chain_db_reclaim_postponed", reason=reason, idle_bytes=idle,
                     took_ms=round((time.monotonic() - started_s) * 1000))  # fmt: skip
        return False
    _clear(db)
    _log.info("chain_db_reclaimed", before_bytes=before, after_bytes=path.stat().st_size,
              took_ms=round((time.monotonic() - started_s) * 1000))  # fmt: skip
    return True


def _clear(db: Db) -> None:
    sql = "DELETE FROM kv_meta WHERE key = ?"
    db.write("reclaim_done", lambda conn: conn.exec_driver_sql(sql, (_DUE_KEY,)))


def _vacuum(raw: sqlite3.Connection, scratch: Path) -> None:
    """临时文件放在库的旁边：余量就是按那块盘查的，而容器里的 /tmp 是内存。"""
    quoted = str(scratch.absolute()).replace("'", "''")
    raw.execute(f"PRAGMA temp_store_directory = '{quoted}'").close()
    try:
        raw.execute("VACUUM").close()
        raw.execute("PRAGMA wal_checkpoint(TRUNCATE)").close()
    finally:
        raw.execute("PRAGMA temp_store_directory = ''").close()
