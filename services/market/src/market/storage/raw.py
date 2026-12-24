"""原始快照归档库：期权链与现货订单簿每隔一段时间各存一份压缩件。

行情库里的期权链只留最新一份、订单簿只留最近几十份，事后想换规则重算、或核对某个时刻的数字就没有
依据。归档放在单独的库文件里：它长得快、可以整个丢掉不要，出了问题也碰不到行情库。

每份件是规范化 JSON 的 zlib 压缩，连同未压缩内容的 SHA-256 一起存；读回时先核对哈希，对不上就报错，
不把坏数据交出去。
"""

from __future__ import annotations

import hashlib
import json
import zlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, cast

from sqlalchemy import Connection, Engine, Index, Table, create_engine, delete, event, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from common.logging import get_logger
from market.domain import Venue
from market.storage import StorageError

__all__ = ["RAW_SCHEMA_VERSION", "RawArchive", "RawKey", "RawSnapshot"]

_log = get_logger(__name__)
RAW_SCHEMA_VERSION: Final = 1
_BUSY_TIMEOUT_MS: Final = 2000
_ZLIB_LEVEL: Final = 9
_CODEC: Final = "json+zlib"


class _RawBase(DeclarativeBase):
    """单独一套表，不进行情库。"""


class RawSnapshotRow(_RawBase):
    """一份归档件。"""

    __tablename__ = "raw_snapshots"

    kind: Mapped[str] = mapped_column(primary_key=True)
    venue: Mapped[str] = mapped_column(primary_key=True)
    market: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    saved_ms: Mapped[int]
    source: Mapped[str]
    codec: Mapped[str]
    sha256: Mapped[str]
    raw_bytes: Mapped[int]
    body: Mapped[bytes]

    __table_args__ = (Index("ix_raw_snapshots_saved", "saved_ms"),)


_RAW: Final = cast("Table", RawSnapshotRow.__table__)


@dataclass(frozen=True, slots=True)
class RawKey:
    """一条归档序列：哪一类、哪一家、哪个市场、哪个标的。"""

    kind: str
    venue: Venue
    market: str
    symbol: str


@dataclass(frozen=True, slots=True)
class RawSnapshot:
    """一份归档件（已解压）。

    Attributes:
        ts_ms: 接口时刻：这份数据是什么时候取到的。
        saved_ms: 存入归档的那一轮的时刻，也是当时拿它做计算所用的「现在」。
        source: 数据来自哪个接口。
        body: 内容，JSON 能表示的值。
    """

    key: RawKey
    ts_ms: int
    saved_ms: int
    source: str
    body: Mapping[str, Any]


def _encode(body: Mapping[str, Any]) -> bytes:
    """规范化 JSON：键排序、无空白；浮点按最短可还原写法，读回来与原值逐位相同。"""
    text = json.dumps(
        dict(body), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return text.encode()


def _pragmas(dbapi_connection: Any, _record: object) -> None:
    cursor = dbapi_connection.cursor()
    try:
        for pragma in (
            f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}",
            "PRAGMA journal_mode=WAL",
            "PRAGMA synchronous=NORMAL",
        ):
            cursor.execute(pragma)
    finally:
        cursor.close()


def _prepare(engine: Engine, url: str) -> None:
    """建表并记下版本；库比代码新时拒绝，免得把看不懂的数据写坏。"""
    with engine.begin() as conn:
        version = int(conn.exec_driver_sql("PRAGMA user_version").scalar_one())
        if version > RAW_SCHEMA_VERSION:
            raise StorageError(f"归档库版本 {version} 比代码支持的 {RAW_SCHEMA_VERSION} 新")
        if version == RAW_SCHEMA_VERSION:
            return
        _RawBase.metadata.create_all(conn)
        conn.exec_driver_sql(f"PRAGMA user_version = {RAW_SCHEMA_VERSION}")
    _log.info("raw_archive_ready", database=make_url(url).database, version=RAW_SCHEMA_VERSION)


class RawArchive:
    """归档库的读写。第一次用到时才打开；每个方法失败都抛 `StorageError`。"""

    def __init__(self, url: str) -> None:
        self._url = url
        self._engine: Engine | None = None

    def _open(self) -> Engine:
        if self._engine is not None:
            return self._engine
        parsed = make_url(self._url)
        if parsed.get_backend_name() != "sqlite" or not parsed.database:
            raise StorageError("归档库只支持 SQLite 文件")
        Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(parsed)
        event.listen(engine, "connect", _pragmas)
        try:
            _prepare(engine, self._url)
        except BaseException:
            engine.dispose()
            raise
        self._engine = engine
        return engine

    def _run[T](self, op: str, work: Callable[[Connection], T]) -> T:
        try:
            with self._open().begin() as conn:
                return work(conn)
        except (SQLAlchemyError, OSError) as exc:
            raise StorageError(f"归档库操作失败（{op}）: {type(exc).__name__}: {exc}") from exc

    def save(self, snapshot: RawSnapshot) -> int:
        """存一份，返回压缩后的字节数；同一时刻的重复存放覆盖原来那份。"""
        raw = _encode(snapshot.body)
        body = zlib.compress(raw, _ZLIB_LEVEL)
        key = snapshot.key
        row = {
            "kind": key.kind, "venue": key.venue, "market": key.market, "symbol": key.symbol,
            "ts_ms": snapshot.ts_ms, "saved_ms": snapshot.saved_ms, "source": snapshot.source,
            "codec": _CODEC, "sha256": hashlib.sha256(raw).hexdigest(), "raw_bytes": len(raw),
            "body": body,
        }  # fmt: skip
        stmt = sqlite_insert(_RAW).values(row)
        stmt = stmt.on_conflict_do_update(
            index_elements=["kind", "venue", "market", "symbol", "ts_ms"],
            set_={name: stmt.excluded[name] for name in row if name not in _KEYS},
        )
        self._run("save", lambda conn: conn.execute(stmt))
        return len(body)

    def last_saved_ms(self, key: RawKey) -> int | None:
        """这条序列最近一次存放的时刻。"""
        stmt = select(func.max(_RAW.c.saved_ms)).where(*_same(key))
        return self._run("last_saved", lambda conn: conn.execute(stmt).scalar())

    def load(self, key: RawKey, at_ms: int) -> RawSnapshot | None:
        """`at_ms` 当时或之前最近存的一份；没有为 None。

        Raises:
            StorageError: 读库失败，或内容与哈希对不上。
        """
        stmt = (
            select(_RAW)
            .where(*_same(key), _RAW.c.saved_ms <= at_ms)
            .order_by(_RAW.c.saved_ms.desc())
            .limit(1)
        )
        row = self._run("load", lambda conn: conn.execute(stmt).first())
        return None if row is None else _decode(key, row)

    def prune_before(self, cutoff_ms: int) -> int:
        """删掉 `cutoff_ms` 之前存的，返回删了几份。"""

        def work(conn: Connection) -> int:
            return int(conn.execute(delete(_RAW).where(_RAW.c.saved_ms < cutoff_ms)).rowcount)

        return self._run("prune", work)

    def close(self) -> None:
        if self._engine is not None:
            self._engine.dispose()
            self._engine = None


_KEYS: Final = frozenset({"kind", "venue", "market", "symbol", "ts_ms"})


def _same(key: RawKey) -> tuple[Any, ...]:
    return (
        _RAW.c.kind == key.kind,
        _RAW.c.venue == key.venue,
        _RAW.c.market == key.market,
        _RAW.c.symbol == key.symbol,
    )


def _decode(key: RawKey, row: Any) -> RawSnapshot:
    label = f"{key.kind}/{key.venue} @ {row.ts_ms}"
    if row.codec != _CODEC:
        raise StorageError(f"归档件的编码不认识（{label}）: {row.codec}")
    try:
        raw = zlib.decompress(row.body)
    except zlib.error as exc:
        raise StorageError(f"归档件解不开（{label}）: {exc}") from exc
    if hashlib.sha256(raw).hexdigest() != row.sha256:
        raise StorageError(f"归档件的内容与哈希对不上（{label}）")
    body = MappingProxyType(json.loads(raw))
    return RawSnapshot(key, row.ts_ms, row.saved_ms, row.source, body)
