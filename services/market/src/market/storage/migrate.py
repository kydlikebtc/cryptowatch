"""表结构迁移：用 SQLite 的 `PRAGMA user_version` 记版本，启动时逐级升级。

原则：**只增不删**——迁移只会新建表 / 索引、给已有表加列，从不改写或删除已有行，所以旧库
（P1 的表结构、`user_version = 0`）升级后数据原样保留。每一步都是幂等的：中途被打断，下次启动
重跑即可；全部成功后才写入新的版本号。

版本：
- 0：P1 的库，或 P2 地基阶段建出来的库（没有版本号）；也可能是全新的空库。
- 1：补齐 P2 的五张表（强平桶、哨兵事件、计算器状态、推送投递记录、交割日痛点历史）与索引。
- 2：`sentinel_events.backfilled`（重建 / 补算期产生的历史事件的标记）。

库的版本比代码新（降级运行）时拒绝启动，避免旧代码按旧结构读写新库。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from sqlalchemy import Connection, Engine, inspect

from common.logging import get_logger
from market.storage import StorageError
from market.storage import models_p2 as _models_p2  # 仅为把 P2 的表登记进 Base.metadata
from market.storage.models import Base

__all__ = ["SCHEMA_VERSION", "Migration", "migrate", "schema_version"]

_log = get_logger(__name__)
_P2_TABLES: Final = _models_p2.__all__
_SQLITE: Final = "sqlite"
_EVENTS_TABLE: Final = "sentinel_events"
_BACKFILLED_COLUMN: Final = "backfilled"


@dataclass(frozen=True, slots=True)
class Migration:
    """一步迁移：把库升到 `version`。`apply` 必须幂等。"""

    version: int
    name: str
    apply: Callable[[Connection], None]


def _create_missing_tables(conn: Connection) -> None:
    """建出所有还不存在的表与索引（已有的表原样不动）。"""
    Base.metadata.create_all(conn)


def _add_backfilled_column(conn: Connection) -> None:
    """地基阶段建的 `sentinel_events` 没有 `backfilled` 列：补上，已有事件一律记为 0。"""
    columns = {column["name"] for column in inspect(conn).get_columns(_EVENTS_TABLE)}
    if _BACKFILLED_COLUMN in columns:
        return
    conn.exec_driver_sql(
        f"ALTER TABLE {_EVENTS_TABLE} ADD COLUMN {_BACKFILLED_COLUMN} BOOLEAN NOT NULL DEFAULT 0"
    )


MIGRATIONS: Final[tuple[Migration, ...]] = (
    Migration(1, "p2_tables", _create_missing_tables),
    Migration(2, "sentinel_events_backfilled", _add_backfilled_column),
)
SCHEMA_VERSION: Final = MIGRATIONS[-1].version
"""当前代码对应的表结构版本。"""


def schema_version(conn: Connection) -> int:
    """库里记录的表结构版本；没记过为 0。"""
    return int(conn.exec_driver_sql("PRAGMA user_version").scalar_one())


def _set_version(conn: Connection, version: int) -> None:
    conn.exec_driver_sql(f"PRAGMA user_version = {int(version)}")


def migrate(engine: Engine) -> int:
    """把库升级到 `SCHEMA_VERSION`，返回升级前的版本。

    非 SQLite 后端没有 `user_version`，只做「补建缺的表」。

    Raises:
        StorageError: 库的版本比代码新。
        sqlalchemy.exc.SQLAlchemyError: 迁移语句执行失败（由调用方统一转换）。
    """
    if engine.dialect.name != _SQLITE:
        with engine.begin() as conn:
            _create_missing_tables(conn)
        return SCHEMA_VERSION
    with engine.begin() as conn:
        before = schema_version(conn)
        if before > SCHEMA_VERSION:
            _log.error("db_schema_too_new", found=before, supported=SCHEMA_VERSION)
            raise StorageError(
                f"数据库表结构版本 {before} 比本程序支持的 {SCHEMA_VERSION} 新，拒绝降级运行"
            )
        existing = sorted(inspect(conn).get_table_names())
        # 无论版本号是多少都先补建缺的表：新库、被手工删过表的库都靠这一步恢复。
        _create_missing_tables(conn)
        applied = []
        for step in MIGRATIONS:
            if step.version <= before:
                continue
            step.apply(conn)
            applied.append(step.name)
        if before != SCHEMA_VERSION:
            _set_version(conn, SCHEMA_VERSION)
        created = sorted(set(inspect(conn).get_table_names()) - set(existing))
    if applied or created:
        _log.info(
            "db_migrated",
            from_version=before,
            to_version=SCHEMA_VERSION,
            applied=applied,
            tables_before=existing,
            tables_created=created,
        )
    return before
