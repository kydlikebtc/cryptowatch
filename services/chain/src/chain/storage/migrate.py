"""`chain.db` 的表结构迁移：版本记在 `PRAGMA user_version`，启动时逐级升级。

一步一个 `BEGIN IMMEDIATE` 事务，步骤与版本号一起生效：断在哪一步，下次就从哪一步接着做；两个进程
同时打开时后到的一方排队，进事务后重新看一遍版本。库已是最新时只读不写。版本比代码新的库拒绝打开。

版本：
- 1：P3 的全部表（规格 5.4、5.8，外加 `hl_budget_minutes`）；
- 2：哨兵事后表现的四张表（P5 规格第 3 节）；
- 3：成交明细换结构，做市地址加按小时的汇总（P6 规格 4.4）。前两版只加不改，这一版要重写一张大表：
  搬数据的部分在 `chain.storage.fills_v3`，所有打开库的入口都会先把它做完。大段文本从这一版起可能是
  压缩过的（见 `chain.storage.packed`），旧程序读不了，也靠版本号拦住。

以后改表结构：在 `MIGRATIONS` 末尾加一步，并同步改 `chain.storage.models*` 的定义。这里的版本号
是 `chain.db` 自己的，与 `market.db` 无关。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Final

from sqlalchemy import Connection, inspect

from chain.errors import StorageError
from chain.storage import compact, fills_v3, models_cex, models_fills, models_ops, models_outcomes
from chain.storage.db import Db
from chain.storage.models import Base, table_of
from common.logging import get_logger

__all__ = ["MIGRATIONS", "SCHEMA_VERSION", "Migration", "migrate"]

_log = get_logger(__name__)
_REGISTERED: Final = (
    models_cex.__all__,
    models_fills.__all__,
    models_ops.__all__,
    models_outcomes.__all__,
)
"""引用一次，保证这几个模块的表已经登记进 `Base.metadata`。"""
_OUTCOME_TABLES: Final = tuple(
    table_of(getattr(models_outcomes, name)) for name in models_outcomes.__all__
)


@dataclass(frozen=True, slots=True)
class Migration:
    """一步迁移：把库升到 `version`。`apply` 必须幂等（补建缺表之后还会再执行）。"""

    version: int
    name: str
    apply: Callable[[Connection], None]


def _create_missing_tables(conn: Connection) -> None:
    """建出还不存在的表与索引，已有的原样不动。"""
    Base.metadata.create_all(conn)


def _create_outcome_tables(conn: Connection) -> None:
    Base.metadata.create_all(conn, tables=_OUTCOME_TABLES)


MIGRATIONS: Final[tuple[Migration, ...]] = (
    Migration(1, "p3_tables", _create_missing_tables),
    Migration(2, "p5_sentinel_outcomes", _create_outcome_tables),
    Migration(fills_v3.VERSION, "p6_compact_fills", fills_v3.start),
)
SCHEMA_VERSION: Final = MIGRATIONS[-1].version
"""当前代码对应的表结构版本。"""


def _version(conn: Connection) -> int:
    return int(conn.exec_driver_sql("PRAGMA user_version").scalar_one())


def _missing_tables(conn: Connection) -> list[str]:
    return sorted(set(Base.metadata.tables) - set(inspect(conn).get_table_names()))


def _check_not_newer(found: int, target: int) -> None:
    if found > target:
        _log.error("chain_db_schema_too_new", found=found, supported=target)
        raise StorageError(
            f"chain.db 的表结构版本 {found} 比本程序支持的 {target} 新，拒绝降级运行"
        )


def _fill_in_tables(conn: Connection, target: int) -> tuple[int, list[str]]:
    """补建缺的表，返回（升级前的版本，建了哪些表）。

    不论版本号是多少都先做这一步：新库、被手工删过表的库都靠它。
    """
    before = _version(conn)
    _check_not_newer(before, target)
    created = _missing_tables(conn)
    _create_missing_tables(conn)
    return before, created


def _apply(conn: Connection, *, step: Migration) -> bool:
    """执行一步；别的进程已经做过的跳过，返回 False。"""
    if _version(conn) >= step.version:
        return False
    step.apply(conn)
    conn.exec_driver_sql(f"PRAGMA user_version = {int(step.version)}")
    return True


def _upgrade(db: Db, steps: Sequence[Migration]) -> int:
    target = steps[-1].version
    before, created = db.write("create_tables", lambda conn: _fill_in_tables(conn, target))
    applied = [
        step.name
        for step in steps
        if step.version > before and db.write(f"migrate_{step.version}", partial(_apply, step=step))
    ]
    _log.info(
        "chain_db_migrated",
        from_version=before,
        to_version=target,
        applied=applied,
        tables_created=created,
    )
    return before


def migrate(db: Db, steps: Sequence[Migration] = MIGRATIONS, *, reclaim: bool = True) -> int:
    """把库升级到 `steps` 的最后一个版本，返回升级前的版本。

    Args:
        reclaim: 升级腾出来的空间要不要顺便还给系统；只查不写的命令不做。

    Raises:
        StorageError: 库的版本比代码新、不满足升级条件（库没有改动），或迁移语句执行失败
            （已经完成的步骤保留，下次接着做）。
    """
    found, missing, unfinished = db.read(
        "schema_version",
        lambda conn: (_version(conn), _missing_tables(conn), fills_v3.is_unfinished(conn)),
    )
    target = steps[-1].version
    _check_not_newer(found, target)
    if found < target or missing:
        if found < fills_v3.VERSION:
            fills_v3.check_ready(db)
        found = _upgrade(db, steps)
        unfinished = True
    if unfinished:
        fills_v3.finish(db)
    if reclaim:
        compact.reclaim_space(db)
    return found
