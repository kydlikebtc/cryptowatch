"""打开研究库：引擎、建表与四个仓储的装配。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.pool import StaticPool

from common.logging import get_logger
from research.errors import StorageError
from research.storage.events import EventRepo
from research.storage.models import Base
from research.storage.panels import PanelRepo
from research.storage.runs import RunRepo
from research.storage.series import SeriesRepo

__all__ = ["ResearchStore", "open_store"]

_log = get_logger(__name__)
_FILE_PRAGMAS: Final = (
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA busy_timeout=5000",
)


@dataclass(frozen=True, slots=True)
class ResearchStore:
    """一个打开的研究库。四个仓储共用同一个引擎。"""

    engine: Engine
    series: SeriesRepo
    panels: PanelRepo
    events: EventRepo
    runs: RunRepo

    def close(self) -> None:
        """释放连接池；关闭后不许再用任何仓储。"""
        self.engine.dispose()


def _apply_pragmas(dbapi_connection: object, _record: object) -> None:
    cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
    try:
        for pragma in _FILE_PRAGMAS:
            cursor.execute(pragma)
    finally:
        cursor.close()


def _create_engine(db_url: str) -> Engine:
    url = make_url(db_url)
    if url.get_backend_name() != "sqlite":
        raise StorageError(f"研究库只支持 SQLite，实际是 {url.get_backend_name()}")
    if url.database in (None, "", ":memory:"):
        return create_engine(url, poolclass=StaticPool, connect_args={"check_same_thread": False})
    Path(url.database).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url)
    event.listen(engine, "connect", _apply_pragmas)
    return engine


def _create_tables(engine: Engine) -> None:
    """建表；失败时先关掉连接池再上抛，不留打开着的连接。"""
    try:
        Base.metadata.create_all(engine)
    except BaseException:
        engine.dispose()
        raise


def open_store(db_url: str) -> ResearchStore:
    """打开（不存在则新建）研究库并建齐 `storage.models` 里的表。

    SQLite 文件库开 WAL、`synchronous=NORMAL`，父目录不存在时创建；`sqlite://` 内存库用于测试。

    Raises:
        StorageError: 连接串不合法、目录建不出来或建表失败。
    """
    try:
        engine = _create_engine(db_url)
        _create_tables(engine)
    except (ArgumentError, SQLAlchemyError, OSError) as exc:
        # 只带异常类型：连接串里可能有口令。
        _log.error("research_db_open_failed", error=type(exc).__name__)
        raise StorageError(f"研究库打不开: {type(exc).__name__}") from exc
    _log.debug("research_db_ready", database=engine.url.database)
    return ResearchStore(
        engine, SeriesRepo(engine), PanelRepo(engine), EventRepo(engine), RunRepo(engine)
    )
