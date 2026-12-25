"""只读中继归档库的副本（哨兵回放用，P6 规格 4.3）。

归档是中继的库，两个服务之间不互相 import，所以这里按表的列名直接读；有测试拿中继自己的仓储写一份
再读，对方改了表结构会先失败。每行的含义（见 docs/07 第 11 节）：`generated_ms` 是内容的生成时刻，
从它到 `last_seen_ms` 中继都还在收到这个块；`body` 是 zlib 压缩的信封 JSON。

常驻服务升级前写下的块是旧契约版本，信封解析会因版本不符拒收，所以这里取出 payload 直接交给当前
模型：契约只加可空字段，旧 payload 读得进来；真读不进来的按「这一份坏了」跳过并计数。
"""

from __future__ import annotations

import json
import sqlite3
import zlib
from bisect import bisect_right
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final
from urllib.parse import quote

from common.logging import get_logger
from contract import FrozenModel

__all__ = ["ArchiveError", "ArchiveReader", "Entry"]

_log = get_logger(__name__)
_INDEX_SQL: Final = """
SELECT generated_ms, last_seen_ms, schema_version FROM block_history
WHERE block = ? ORDER BY generated_ms
"""
_BODY_SQL: Final = "SELECT body FROM block_history WHERE block = ? AND generated_ms = ?"
_BUSY_TIMEOUT_S: Final = 5.0


class ArchiveError(Exception):
    """归档副本打不开或不是归档库；消息不含路径。"""


@dataclass(frozen=True, slots=True)
class Entry:
    """归档里的一份块（不含内容）。"""

    generated_ms: int
    last_seen_ms: int
    schema_version: str

    def seen_by(self, now_ms: int) -> int:
        """站在 `now_ms` 看，最近一次收到这份内容的时刻。"""
        return min(self.last_seen_ms, now_ms)


class ArchiveReader:
    """一份归档副本。索引一次读进内存，内容按需取；用完要 `close`。"""

    def __init__(self, path: Path) -> None:
        """
        Raises:
            ArchiveError: 文件不存在、打不开、或里面没有归档表。
        """
        if not path.is_file():
            raise ArchiveError("归档副本不存在")
        uri = f"file:{quote(str(path.absolute()))}?mode=ro"
        try:
            self._conn = sqlite3.connect(uri, uri=True, timeout=_BUSY_TIMEOUT_S)
            self._conn.execute("PRAGMA query_only = ON").close()
        except sqlite3.Error as exc:
            raise ArchiveError(f"归档副本打不开: {type(exc).__name__}") from exc
        self._index: dict[str, tuple[Entry, ...]] = {}
        self._times: dict[str, tuple[int, ...]] = {}
        self.unreadable: Counter[str] = Counter()

    def close(self) -> None:
        """可重复调用。"""
        self._conn.close()

    def entries(self, block: str) -> tuple[Entry, ...]:
        """某个块的全部行，按生成时刻升序。

        Raises:
            ArchiveError: 读不了。
        """
        if block not in self._index:
            try:
                with closing(self._conn.execute(_INDEX_SQL, (block,))) as rows:
                    found = tuple(Entry(*row) for row in rows)
            except sqlite3.Error as exc:
                raise ArchiveError(f"归档副本读不了（{exc}）") from exc
            self._index[block] = found
            self._times[block] = tuple(entry.generated_ms for entry in found)
        return self._index[block]

    def latest(self, block: str, at_ms: int) -> Entry | None:
        """不晚于 `at_ms` 的最近一份；没有为 None。"""
        entries = self.entries(block)
        at = bisect_right(self._times[block], at_ms)
        return entries[at - 1] if at else None

    def payload(self, block: str, generated_ms: int) -> dict[str, Any] | None:
        """某一份块的 payload 原文；内容损坏为 None，记日志并计数。

        Raises:
            ArchiveError: 读不了。
        """
        try:
            with closing(self._conn.execute(_BODY_SQL, (block, generated_ms))) as rows:
                row = rows.fetchone()
        except sqlite3.Error as exc:
            raise ArchiveError(f"归档副本读不了（{exc}）") from exc
        if row is None:
            return None
        try:
            payload = json.loads(zlib.decompress(row[0]))["payload"]
        except (zlib.error, ValueError, KeyError, TypeError) as exc:
            self._skip(block, generated_ms, exc)
            return None
        return payload if isinstance(payload, dict) else None

    def load[T: FrozenModel](self, block: str, generated_ms: int, model: type[T]) -> T | None:
        """某一份块，按当前契约的模型解析；读不进来为 None，记日志并计数。

        Raises:
            ArchiveError: 读不了。
        """
        payload = self.payload(block, generated_ms)
        if payload is None:
            return None
        try:
            return model.model_validate(payload)
        except ValueError as exc:
            self._skip(block, generated_ms, exc)
            return None

    def _skip(self, block: str, generated_ms: int, exc: Exception) -> None:
        self.unreadable[block] += 1
        _log.warning(
            "archive_block_unreadable", block=block, generated_ms=generated_ms,
            error=type(exc).__name__, detail=str(exc)[:200],
        )  # fmt: skip
