"""归档测试共用的小工具：造块、直接查归档库、一个可以拿在手里的写锁。"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from relay.archive.store import ArchiveStore, RecordOutcome
from relay.blocks import StoredBlock
from relay.testing import START_MS

MINUTE_MS = 60_000
HOUR_MS = 60 * MINUTE_MS
DAY_MS = 24 * HOUR_MS
WAIT_S = 5


def make_block(
    name: str = "market", at_ms: int = START_MS, content: str = "a", *, received_ms: int = 0
) -> StoredBlock:
    """内容由 `content` 决定的块；`content` 相同则哈希相同。"""
    body = f'{{"block":"{name}","content":"{content}","generated_ms":{at_ms}}}'.encode()
    return StoredBlock(
        name=name,
        content_hash=hashlib.sha256(content.encode()).hexdigest(),
        generated_ms=at_ms,
        body=body,
        received_ms=received_ms or at_ms + 500,
    )


def record(store: ArchiveStore, block: StoredBlock, min_gap_ms: int = 0) -> RecordOutcome:
    return store.record(block, schema_version=f"{block.name}-1.0", min_gap_ms=min_gap_ms)


def fill(store: ArchiveStore, name: str, times: Iterator[int] | range | tuple[int, ...]) -> None:
    """每个时刻写一份内容各不相同的块。"""
    for at_ms in times:
        record(store, make_block(name, at_ms, f"{name}@{at_ms}"))


def db_path(tmp_path: Path) -> Path:
    return tmp_path / "archive.db"


def rows(path: Path, name: str = "market") -> list[tuple[int, int]]:
    """绕开仓储直接查库：[(generated_ms, last_seen_ms)]，升序。"""
    with sqlite3.connect(path) as conn:
        found = conn.execute(
            "SELECT generated_ms, last_seen_ms FROM block_history WHERE block = ? "
            "ORDER BY generated_ms",
            (name,),
        ).fetchall()
    conn.close()
    return [(int(a), int(b)) for a, b in found]


@contextmanager
def write_locked(path: Path) -> Iterator[None]:
    """占住归档库的写锁：别的连接写入会一直等到 busy_timeout 然后失败。"""
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield
    finally:
        conn.execute("ROLLBACK")
        conn.close()
