"""归档库的行数与体量。只读打开、不建库、不建表，结果缓存一小段时间。

归档由另一个模块写（规格第 11 节），这里只认它的表名与 `(block, generated_ms)` 两列：
按主键就能数完，不去碰 `body`；体量用文件大小（含尚未合并的 WAL）。
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Final, Literal

from sqlalchemy.engine import make_url

from common.clock import Clock
from common.logging import get_logger
from relay.config import Settings

__all__ = ["ArchiveStats", "ArchiveStatsReader", "read_archive_stats"]

_log = get_logger(__name__)

_MS: Final = 1000
_BUSY_TIMEOUT_S: Final = 1.0
_WAL_SUFFIXES: Final = ("", "-wal")
_COUNT_SQL: Final = (
    "SELECT block, COUNT(*), MIN(generated_ms), MAX(generated_ms) "
    "FROM block_history GROUP BY block ORDER BY block"
)
_HAS_TABLE_SQL: Final = "SELECT 1 FROM sqlite_master WHERE type='table' AND name='block_history'"

ArchiveState = Literal["ok", "disabled", "missing", "unsupported", "error"]


@dataclass(frozen=True, slots=True)
class ArchivedBlock:
    name: str
    rows: int
    oldest_ms: int
    newest_ms: int


@dataclass(frozen=True, slots=True)
class ArchiveStats:
    """`state` 不是 ok 时数字为 None：没归档过不等于 0 行。"""

    state: ArchiveState
    checked_ms: int
    rows: int | None = None
    bytes: int | None = None
    blocks: tuple[ArchivedBlock, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def _file_bytes(path: Path) -> int:
    files = (path.with_name(path.name + suffix) for suffix in _WAL_SUFFIXES)
    return sum(file.stat().st_size for file in files if file.exists())


def _query(path: Path) -> tuple[ArchivedBlock, ...] | None:
    """每个块一行；归档表还没建返回 None。"""
    uri = f"{path.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=_BUSY_TIMEOUT_S)) as connection:
        if connection.execute(_HAS_TABLE_SQL).fetchone() is None:
            return None
        return tuple(ArchivedBlock(*row) for row in connection.execute(_COUNT_SQL))


def read_archive_stats(settings: Settings, now_ms: int) -> ArchiveStats:
    """任何情况都不抛异常：健康页不能因为归档库有问题就整页打不开。"""
    if not settings.archive_enabled:
        return ArchiveStats("disabled", now_ms)
    url = make_url(settings.archive_db_url)
    if url.get_backend_name() != "sqlite" or not url.database:
        return ArchiveStats("unsupported", now_ms)
    path = Path(url.database)
    if not path.exists():
        return ArchiveStats("missing", now_ms)
    try:
        blocks = _query(path)
        size = _file_bytes(path)
    except (sqlite3.Error, OSError) as exc:
        _log.warning("admin_archive_unreadable", path=str(path), error=str(exc))
        return ArchiveStats("error", now_ms)
    if blocks is None:
        return ArchiveStats("missing", now_ms)
    return ArchiveStats("ok", now_ms, sum(block.rows for block in blocks), size, blocks)


class ArchiveStatsReader:
    """带缓存；同一时刻只有一个线程在数。"""

    def __init__(self, settings: Settings, clock: Clock, *, ttl_s: int) -> None:
        self._settings = settings
        self._clock = clock
        self._ttl_ms = ttl_s * _MS
        self._cached: ArchiveStats | None = None
        self._lock = threading.Lock()

    def get(self) -> ArchiveStats:
        with self._lock:
            now_ms = self._clock.now_ms()
            cached = self._cached
            if cached is None or now_ms - cached.checked_ms >= self._ttl_ms:
                cached = read_archive_stats(self._settings, now_ms)
                self._cached = cached
            return cached
