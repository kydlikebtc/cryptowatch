"""归档库：表 `block_history` 与它的仓储（P4 规格第 11 节）。

单独一个文件，不放进存订阅码的那个库：体量大、可丢失。构造时不碰磁盘，第一次读写时才建库建表，
所以归档盘坏了不影响中继启动，修好之后也不用重启。数据库层的任何错误统一抛 `ArchiveError`。

每行的时间含义（都在计算节点的时钟上，除 `received_ms`）：

- `generated_ms`：这份内容的生成时刻，主键的一部分；
- `last_seen_ms`：从 `generated_ms` 起，一直到这个时刻中继都还在收到这个块。内容没变的重发、
  因限频没有另存的、抽稀时删掉的，都会把它往后推——回放据此判断「当时是不是已经停更」。
  后两种情况下内容其实可能变过，以 `generated_ms` 为准说明这份内容是什么时候的。
"""

from __future__ import annotations

import threading
import zlib
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

from sqlalchemy import (
    BigInteger,
    Connection,
    Engine,
    LargeBinary,
    String,
    create_engine,
    delete,
    event,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from common.dbaccess import access_context, access_note, is_access_denied, probe_write
from common.logging import get_logger
from relay.blocks import StoredBlock

_log = get_logger(__name__)

_BUSY_TIMEOUT_MS: Final = 5000


class ArchiveError(Exception):
    """归档库不可用、读写失败或内容损坏。"""


class RecordOutcome(StrEnum):
    """一份块写进归档之后的结果。"""

    STORED = "stored"  # 新增一行
    REPLACED = "replaced"  # 同一生成时刻推了不同内容，换成后一份
    UNCHANGED = "unchanged"  # 内容与上一行相同，只推进 last_seen_ms
    THROTTLED = "throttled"  # 离相邻的行不到限频间隔，只推进 last_seen_ms


@dataclass(frozen=True, slots=True)
class Snapshot:
    """取回的一份快照；`body` 是当时下发的信封原文。"""

    block: str
    generated_ms: int
    last_seen_ms: int
    body: bytes


@dataclass(frozen=True, slots=True)
class BlockSpan:
    """一个块在允许范围内可回看的区间与份数。"""

    name: str
    first_ms: int
    last_ms: int
    count: int


@dataclass(frozen=True, slots=True)
class Merge:
    """抽稀的一格：留下 `keeper_ms` 那行，删掉 `doomed_ms` 各行并把它们的 last_seen 并过来。"""

    keeper_ms: int
    doomed_ms: tuple[int, ...]


class ArchiveBase(DeclarativeBase):
    pass


class HistoryRow(ArchiveBase):
    # `body` 放最后：只读前面几列时 SQLite 不用碰大字段的溢出页。
    __tablename__ = "block_history"

    block: Mapped[str] = mapped_column(String(64), primary_key=True)
    generated_ms: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(80), nullable=False)
    received_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    last_seen_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    body: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)


@dataclass(frozen=True, slots=True)
class _Head:
    generated_ms: int
    content_hash: str
    last_seen_ms: int


def _pragmas(dbapi_connection: Any, _record: object) -> None:
    """每条新连接：WAL、忙等待；归档可丢失，不必每次提交都 fsync。"""
    previous = dbapi_connection.autocommit
    dbapi_connection.autocommit = True
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
    finally:
        cursor.close()
        dbapi_connection.autocommit = previous


def _previous(conn: Connection, block: str, at_ms: int) -> _Head | None:
    """不晚于 `at_ms` 的最近一行（不取大字段）。"""
    row = conn.execute(
        select(HistoryRow.generated_ms, HistoryRow.content_hash, HistoryRow.last_seen_ms)
        .where(HistoryRow.block == block, HistoryRow.generated_ms <= at_ms)
        .order_by(HistoryRow.generated_ms.desc())
        .limit(1)
    ).first()
    return None if row is None else _Head(row[0], row[1], row[2])


def _next_ms(conn: Connection, block: str, after_ms: int) -> int | None:
    return conn.execute(
        select(func.min(HistoryRow.generated_ms)).where(
            HistoryRow.block == block, HistoryRow.generated_ms > after_ms
        )
    ).scalar()


def _touch(conn: Connection, block: str, head: _Head, seen_ms: int) -> None:
    """把某行的 last_seen 往后推；迟到的旧份不会把它往回拨。"""
    if seen_ms <= head.last_seen_ms:
        return
    conn.execute(
        update(HistoryRow)
        .where(HistoryRow.block == block, HistoryRow.generated_ms == head.generated_ms)
        .values(last_seen_ms=seen_ms)
    )


class ArchiveStore:
    """线程安全：写入线程与接口的线程池共用一个引擎，每次操作各取一条连接。"""

    def __init__(self, db_url: str) -> None:
        """
        Raises:
            ArchiveError: `db_url` 不是合法的数据库地址（文件打不开不算，见模块说明）。
        """
        try:
            self._url = make_url(db_url)
            self._engine: Engine = create_engine(self._url)
        except SQLAlchemyError as exc:
            raise ArchiveError("RELAY_ARCHIVE_DB_URL 不是合法的数据库地址") from exc
        self._is_sqlite = self._url.drivername.startswith("sqlite")
        if self._is_sqlite:
            event.listen(self._engine, "connect", _pragmas)
        self._schema_ready = False
        self._reported_unwritable = False
        self._schema_lock = threading.Lock()

    def close(self) -> None:
        self._engine.dispose()

    # ------------------------------------------------------------ 写

    def record(
        self, block: StoredBlock, *, schema_version: str, min_gap_ms: int = 0
    ) -> RecordOutcome:
        """归档一份块。内容与上一行相同、或离相邻行不到 `min_gap_ms` 时不新增行。

        Raises:
            ArchiveError: 归档库写不进。
        """
        body = zlib.compress(block.body)  # 放在事务外面，不占着写锁压缩
        name, at_ms = block.name, block.generated_ms
        with self._transaction("record") as conn:
            head = _previous(conn, name, at_ms)
            if head is not None and head.content_hash == block.content_hash:
                _touch(conn, name, head, at_ms)
                return RecordOutcome.UNCHANGED
            values = {
                "content_hash": block.content_hash,
                "schema_version": schema_version,
                "received_ms": block.received_ms,
                "body": body,
            }
            if head is not None and head.generated_ms == at_ms:
                conn.execute(
                    update(HistoryRow)
                    .where(HistoryRow.block == name, HistoryRow.generated_ms == at_ms)
                    .values(**values)
                )
                return RecordOutcome.REPLACED
            if min_gap_ms > 0 and self._too_close(conn, block, head, min_gap_ms):
                return RecordOutcome.THROTTLED
            conn.execute(
                insert(HistoryRow).values(
                    block=name, generated_ms=at_ms, last_seen_ms=at_ms, **values
                )
            )
            return RecordOutcome.STORED

    @staticmethod
    def _too_close(
        conn: Connection, block: StoredBlock, head: _Head | None, min_gap_ms: int
    ) -> bool:
        if head is not None and block.generated_ms - head.generated_ms < min_gap_ms:
            _touch(conn, block.name, head, block.generated_ms)
            return True
        following = _next_ms(conn, block.name, block.generated_ms)
        return following is not None and following - block.generated_ms < min_gap_ms

    def merge(self, block: str, merges: Sequence[Merge]) -> int:
        """一个事务里执行若干格抽稀，返回删除的行数。

        Raises:
            ArchiveError: 归档库写不进。
        """
        with self._transaction("merge") as conn:
            for item in merges:
                doomed = (HistoryRow.block == block, HistoryRow.generated_ms.in_(item.doomed_ms))
                seen = conn.execute(select(func.max(HistoryRow.last_seen_ms)).where(*doomed))
                last_ms = seen.scalar()
                head = _previous(conn, block, item.keeper_ms)
                if head is not None and last_ms is not None:
                    _touch(conn, block, head, last_ms)
                conn.execute(delete(HistoryRow).where(*doomed))
        return sum(len(item.doomed_ms) for item in merges)

    def expire(self, block: str, before_ms: int, *, limit: int) -> int:
        """删掉 `last_seen_ms` 早于 `before_ms` 的行，最多 `limit` 行；返回删除的行数。

        Raises:
            ArchiveError: 归档库写不进。
        """
        with self._transaction("expire") as conn:
            expired = conn.execute(
                select(HistoryRow.generated_ms)
                .where(
                    HistoryRow.block == block,
                    # 先按主键缩小范围：last_seen 不早于 generated，过期的行一定满足这一条。
                    HistoryRow.generated_ms < before_ms,
                    HistoryRow.last_seen_ms < before_ms,
                )
                .order_by(HistoryRow.generated_ms)
                .limit(limit)
            ).scalars()
            doomed = tuple(expired)
            if doomed:
                conn.execute(
                    delete(HistoryRow).where(
                        HistoryRow.block == block, HistoryRow.generated_ms.in_(doomed)
                    )
                )
        return len(doomed)

    # ------------------------------------------------------------ 读

    def snapshot_at(self, block: str, at_ms: int) -> Snapshot | None:
        """`generated_ms ≤ at_ms` 的最近一份；没有返回 None。

        Raises:
            ArchiveError: 归档库读不了，或这一行的内容损坏。
        """
        with self._transaction("snapshot_at") as conn:
            row = conn.execute(
                select(HistoryRow.generated_ms, HistoryRow.last_seen_ms, HistoryRow.body)
                .where(HistoryRow.block == block, HistoryRow.generated_ms <= at_ms)
                .order_by(HistoryRow.generated_ms.desc())
                .limit(1)
            ).first()
        if row is None:
            return None
        try:
            body = zlib.decompress(row[2])
        except zlib.error as exc:
            _log.error("archive_body_corrupt", block=block, generated_ms=row[0], error=str(exc))
            raise ArchiveError(f"块 {block!r} 的快照损坏") from exc
        return Snapshot(block=block, generated_ms=row[0], last_seen_ms=row[1], body=body)

    def spans(self, blocks: Sequence[str], *, since_ms: int) -> tuple[BlockSpan, ...]:
        """各块从 `since_ms` 起可回看的区间；没有数据的块不出现。

        Raises:
            ArchiveError: 归档库读不了。
        """
        with self._transaction("spans") as conn:
            found = (self._span(conn, name, since_ms) for name in blocks)
            return tuple(span for span in found if span is not None)

    @staticmethod
    def _span(conn: Connection, block: str, since_ms: int) -> BlockSpan | None:
        # 计数与首行只走主键索引，不碰大字段；末行再单独取一次。
        row = conn.execute(
            select(func.min(HistoryRow.generated_ms), func.count()).where(
                HistoryRow.block == block, HistoryRow.generated_ms >= since_ms
            )
        ).one()
        first_ms: int | None = row[0]
        count: int = row[1]
        carried = _previous(conn, block, since_ms - 1)
        if carried is not None and carried.last_seen_ms >= since_ms:
            first_ms, count = since_ms, count + 1
        if first_ms is None:
            return None
        newest = conn.execute(
            select(HistoryRow.last_seen_ms)
            .where(HistoryRow.block == block)
            .order_by(HistoryRow.generated_ms.desc())
            .limit(1)
        ).scalar_one()
        return BlockSpan(name=block, first_ms=first_ms, last_ms=newest, count=count)

    def block_names(self) -> tuple[str, ...]:
        """归档里出现过的块名，升序。

        Raises:
            ArchiveError: 归档库读不了。
        """
        with self._transaction("block_names") as conn:
            names = conn.execute(select(HistoryRow.block).distinct().order_by(HistoryRow.block))
            return tuple(names.scalars())

    def times(self, block: str, start_ms: int, end_ms: int) -> tuple[int, ...]:
        """`[start_ms, end_ms)` 内各行的生成时刻，升序。

        Raises:
            ArchiveError: 归档库读不了。
        """
        with self._transaction("times") as conn:
            found = conn.execute(
                select(HistoryRow.generated_ms)
                .where(
                    HistoryRow.block == block,
                    HistoryRow.generated_ms >= start_ms,
                    HistoryRow.generated_ms < end_ms,
                )
                .order_by(HistoryRow.generated_ms)
            )
            return tuple(found.scalars())

    # ------------------------------------------------------------ 内部

    @contextmanager
    def _transaction(self, operation: str) -> Iterator[Connection]:
        """正常退出提交，异常回滚；数据库层的错误换成 ArchiveError（日志由调用方按场景记）。"""
        try:
            self._ensure_schema()
            with self._engine.begin() as conn:
                yield conn
        except (SQLAlchemyError, OSError) as exc:
            denied = is_access_denied(exc)
            if denied or _table_missing(exc):
                self._forget_file(exc)
            if not denied:
                raise ArchiveError(f"归档库操作失败（{operation}）: {exc}") from exc
            note = access_note(exc)
            raise ArchiveError(f"归档库打不开或不可写（{operation}）{note}: {exc}") from exc

    def _forget_file(self, exc: Exception) -> None:
        """丢掉连接、下次重新建表：这样属主改对之后，或者干脆删掉文件之后，都不用重启。

        两步在同一把锁里：中间要是有别的线程用旧连接「建过表」，换了文件之后就再也不会建表了。
        """
        with self._schema_lock:
            self._schema_ready = False
            self._engine.dispose()
            if is_access_denied(exc):
                self._note_unwritable(exc)

    def _ensure_schema(self) -> None:
        with self._schema_lock:
            if self._schema_ready:
                return
            if self._is_sqlite and self._url.database:
                Path(self._url.database).parent.mkdir(parents=True, exist_ok=True)
            ArchiveBase.metadata.create_all(self._engine)
            self._schema_ready = True
            self._check_writable()

    def _check_writable(self) -> None:
        """建表成功不等于写得进：写不进要明说，但不抛——已有的快照还能回看，也不影响接收。"""
        try:
            probe_write(self._engine)
        except SQLAlchemyError as exc:
            self._note_unwritable(exc)
            return
        self._reported_unwritable = False
        _log.info("archive_ready", url=self._url.render_as_string(hide_password=True))

    def _note_unwritable(self, exc: Exception) -> None:
        """每次写失败都会走到这里，只在变化时记一条。要在 `_schema_lock` 里调用。"""
        if self._reported_unwritable:
            return
        self._reported_unwritable = True
        url, context = (
            self._url.render_as_string(hide_password=True),
            access_context(exc, self._url),
        )
        _log.error("archive_not_writable", url=url, error=str(exc), **context)


def _table_missing(exc: Exception) -> bool:
    """文件在建表之后被删掉，新连接会建出一个空库，于是报「没有这张表」。"""
    return "no such table" in str(getattr(exc, "orig", ""))
