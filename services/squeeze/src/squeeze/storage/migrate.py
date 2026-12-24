"""`squeeze.db` 的表结构迁移：版本记在 `PRAGMA user_version`，启动时逐级升级（规格 08 第 5.1 节）。

原则：**只增不删**——只新建表 / 索引、给已有表加「可空或带默认值」的列，不改写也不删除已有的行。
全部步骤在一个 `BEGIN IMMEDIATE` 事务里完成：要么整套生效，要么库原样不动；两个进程同时打开时
后到的一方排队，进事务后重新看一遍版本。库已是最新时只读不写。

日志模式的切换不在这里：旧库是回滚日志模式，而切到 WAL 不能在事务里做，由 `squeeze.storage.engine`
在迁移之前完成。

版本：
- 0：第一版的库（没有版本号），也可能是全新的空库。
- 1：扫描记录、候选、信号、归因、放弃标记五张表，作为基线。
- 2：新表 `stage_spells`（每个合约当前所处阶段与进入时刻，时刻不明为空）；`signals` 加
  `prev_stage_code`（由哪个阶段进入）。
- 3：新表 `score_inputs`（打分输入留存）与 `round_prices`（每轮的全市场价格）；`signal_outcomes`
  加同期基准三列，旧行为空，由 `python -m squeeze.benchfill` 补算。

以后改表结构：在 `MIGRATIONS` 末尾加一步，并同步改 `squeeze.storage.models`，新列放在类的最后（新库
与升级上来的库列顺序才一致）。库的版本比代码新时拒绝启动。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from sqlalchemy import Connection, Engine, inspect

from common.logging import get_logger
from squeeze.storage.errors import StorageError
from squeeze.storage.models import Base

__all__ = ["MIGRATIONS", "SCHEMA_VERSION", "Migration", "add_columns", "migrate"]

_log = get_logger(__name__)
_SQLITE: Final = "sqlite"


@dataclass(frozen=True, slots=True)
class Migration:
    """一步迁移：把库升到 `version`。`apply` 必须幂等（全新的库也会逐步执行一遍）。"""

    version: int
    name: str
    apply: Callable[[Connection], None]


def _create_missing_tables(conn: Connection) -> None:
    """建出还不存在的表与索引，已有的原样不动。"""
    Base.metadata.create_all(conn)


def add_columns(conn: Connection, table: str, columns: Mapping[str, str]) -> None:
    """给 `table` 补上还没有的列（列名 → 类型与约束）。"""
    existing = {column["name"] for column in inspect(conn).get_columns(table)}
    for name, definition in columns.items():
        if name not in existing:
            conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def _add_stage_spells(conn: Connection) -> None:
    _create_missing_tables(conn)
    add_columns(conn, "signals", {"prev_stage_code": "VARCHAR"})


def _add_archive(conn: Connection) -> None:
    _create_missing_tables(conn)
    add_columns(
        conn,
        "signal_outcomes",
        {"btc_ret_pct": "DOUBLE", "peers_ret_pct": "DOUBLE", "peers_n": "INTEGER"},
    )


MIGRATIONS: Final[tuple[Migration, ...]] = (
    Migration(1, "base_tables", _create_missing_tables),
    Migration(2, "stage_spells", _add_stage_spells),
    Migration(3, "archive_and_benchmarks", _add_archive),
)
SCHEMA_VERSION: Final = MIGRATIONS[-1].version
"""当前代码对应的表结构版本。"""


def _version(conn: Connection) -> int:
    return int(conn.exec_driver_sql("PRAGMA user_version").scalar_one())


def _missing_tables(conn: Connection) -> list[str]:
    return sorted(set(Base.metadata.tables) - set(inspect(conn).get_table_names()))


def _check_not_newer(found: int, target: int) -> None:
    if found > target:
        _log.error("squeeze_db_schema_too_new", found=found, supported=target)
        raise StorageError(
            f"squeeze.db 的表结构版本 {found} 比本程序支持的 {target} 新，拒绝降级运行"
        )


def _upgrade(engine: Engine, steps: Sequence[Migration]) -> int:
    """拿到写锁后在一个事务里升级，返回升级前的版本。"""
    target = steps[-1].version
    with engine.begin() as conn:
        # 必须显式开启：驱动只在第一条 INSERT / UPDATE 之前才隐式开事务，建表语句会各自立即生效。
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        before = _version(conn)  # 再读一次：排队期间可能已被另一个进程升级过
        _check_not_newer(before, target)
        created = _missing_tables(conn)
        # 不论版本号是多少都先补建缺的表：新库、被手工删过表的库都靠这一步恢复。
        _create_missing_tables(conn)
        pending = [step for step in steps if step.version > before]
        for step in pending:
            step.apply(conn)
        if pending:
            conn.exec_driver_sql(f"PRAGMA user_version = {int(target)}")
    if pending or created:
        _log.info(
            "squeeze_db_migrated",
            from_version=before,
            to_version=target,
            applied=[step.name for step in pending],
            tables_created=created,
        )
    return before


def migrate(engine: Engine, steps: Sequence[Migration] = MIGRATIONS) -> int:
    """把库升级到 `steps` 的最后一个版本，返回升级前的版本。

    非 SQLite 后端没有 `user_version`，只补建缺的表；给已有的表加列要自己做。

    Raises:
        StorageError: 库的版本比代码新。
        sqlalchemy.exc.SQLAlchemyError: 迁移语句执行失败，库保持原样（由调用方统一转换）。
    """
    if engine.dialect.name != _SQLITE:
        with engine.begin() as conn:
            _create_missing_tables(conn)
        return steps[-1].version
    with engine.connect() as conn:
        found, missing = _version(conn), _missing_tables(conn)
    _check_not_newer(found, steps[-1].version)
    if found == steps[-1].version and not missing:
        return found
    return _upgrade(engine, steps)
