"""`relay.db` 的表结构迁移：版本记在 `PRAGMA user_version`，打开库时逐级升级（规格 08 第 5.1 节）。

原则：**只增不删**——只新建表 / 索引、给已有表加「可空或带默认值」的列，不改写也不删除已有的行。
全部步骤在一个 `BEGIN IMMEDIATE` 事务里完成：要么整套生效，要么库原样不动；两个进程同时打开时
后到的一方排队，进事务后重新看一遍版本。库已是最新时只读不写，命令行的查询因此不会改库。

库比代码新时**告警后继续运行**，与其余几个库不同：只加列的新库，旧代码照样能读写；拒绝启动会逼人
恢复旧备份，把那之后的吊销、延期、踢人一起退回去。

版本：
- 0：第一版的库（没有版本号），也可能是全新的空库。
- 1：订阅码、会话、登录审计三张表，作为基线。
- 2：`login_audit` 加 `session_id`（这次登录建的会话）与 `evicted`（这次登录挤下线几台）。
- 3：`login_audit` 加（结果, 时刻, 来源）索引，供登录限速查近期成功登录过的来源。

以后改表结构：在 `MIGRATIONS` 末尾加一步，并同步改 `relay.tables`，新列放在类的最后（新库与升级
上来的库列顺序才一致）。管理后台的两张表平时由 `relay.admin.store` 自己建，要改它们也在这里加一步：
没启用过后台的库没有这两张表，`add_columns` 会跳过，以后启用时直接按新结构建。归档库可以删掉重建，
不归这里管。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from sqlalchemy import Connection, Engine, inspect
from sqlalchemy.exc import SQLAlchemyError

from common.logging import get_logger
from relay.tables import Base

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
    """给 `table` 补上还没有的列（列名 → 类型与约束）；表不存在就跳过。"""
    inspector = inspect(conn)
    if not inspector.has_table(table):
        _log.info("relay_db_table_absent", table=table, skipped=sorted(columns))
        return
    existing = {column["name"] for column in inspector.get_columns(table)}
    for name, definition in columns.items():
        if name not in existing:
            conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def _add_login_evictions(conn: Connection) -> None:
    columns = {"session_id": "INTEGER", "evicted": "INTEGER NOT NULL DEFAULT 0"}
    add_columns(conn, "login_audit", columns)


def _index_recent_logins(conn: Connection) -> None:
    """与 `relay.tables` 里的定义一致；刚建出来的表已经带着它。"""
    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_login_audit_result_at_ip ON login_audit (result, at, ip)"
    )


MIGRATIONS: Final[tuple[Migration, ...]] = (
    Migration(1, "base_tables", _create_missing_tables),
    Migration(2, "login_audit_evictions", _add_login_evictions),
    Migration(3, "login_audit_recent_logins", _index_recent_logins),
)
SCHEMA_VERSION: Final = MIGRATIONS[-1].version
"""当前代码对应的表结构版本。"""


def _version(conn: Connection) -> int:
    return int(conn.exec_driver_sql("PRAGMA user_version").scalar_one())


def _missing_tables(conn: Connection) -> list[str]:
    return sorted(set(Base.metadata.tables) - set(inspect(conn).get_table_names()))


def _warn_if_newer(found: int, target: int) -> bool:
    if found <= target:
        return False
    _log.warning(
        "relay_db_schema_too_new",
        found=found,
        supported=target,
        hint="库由更新的版本升级过；只加过列，继续运行，不要为此恢复旧备份",
    )
    return True


def _upgrade(engine: Engine, steps: Sequence[Migration]) -> int:
    """拿到写锁后在一个事务里升级，返回升级前的版本。"""
    target = steps[-1].version
    with engine.begin() as conn:
        # 必须显式开启：驱动只在第一条 INSERT / UPDATE 之前才隐式开事务，建表语句会各自立即生效。
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        before = _version(conn)  # 再读一次：排队期间可能已被另一个进程升级过
        if _warn_if_newer(before, target):
            return before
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
            "relay_db_migrated",
            from_version=before,
            to_version=target,
            applied=[step.name for step in pending],
            tables_created=created,
        )
    return before


def migrate(
    engine: Engine, steps: Sequence[Migration] = MIGRATIONS, *, require_write: bool = True
) -> int:
    """把库升级到 `steps` 的最后一个版本，返回升级前的版本。

    非 SQLite 后端没有 `user_version`，只补建缺的表；给已有的表加列要自己做。

    Args:
        require_write: 只读不写的用法（命令行的查询）关掉它：库落后又升级不了（没权限、写锁一直
            被占、磁盘满）时按旧结构读，只告警。这样的命令因此不能依赖新加的列。

    Raises:
        sqlalchemy.exc.SQLAlchemyError: 迁移语句执行失败，库保持原样（由调用方统一转换）。
    """
    if engine.dialect.name != _SQLITE:
        with engine.begin() as conn:
            _create_missing_tables(conn)
        return steps[-1].version
    with engine.connect() as conn:
        found, missing = _version(conn), _missing_tables(conn)
    if _warn_if_newer(found, steps[-1].version) or (found == steps[-1].version and not missing):
        return found
    try:
        return _upgrade(engine, steps)
    except SQLAlchemyError as exc:
        if require_write or missing:
            raise
        _log.warning(
            "relay_db_upgrade_skipped", found=found, supported=steps[-1].version, error=str(exc)
        )
        return found
