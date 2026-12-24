"""表结构迁移：用 SQLite 的 `PRAGMA user_version` 记版本，启动时逐级升级。

原则：**只增不删**——迁移只新建表 / 索引、给已有表加列、把已有行换算到新口径（只有版本 3），从不
删除行，所以旧库（P1 的表结构、`user_version = 0`）升级后一行不少。

独占：版本号落后时先独占整个库（`_begin_exclusive`），还有别的进程开着它就拒绝升级，一行不改。
- 版本号只在打开库时查一次。旧版进程若还在跑，升级之后它照样按旧口径写，那些行再也不会被换算，
  也不报错；所以任何子命令（包括只读历史的 `history-replay`）都不许在它停掉之前升级。
- 靠 SQLite 自己的锁判断，不看「最新一行有多新」：WAL 库的每个连接从第一次读写到关闭一直持有共享锁，
  空闲的旧进程也看得出来；刚停掉旧服务就启动新版则不会误拒。锁只在同一台机器（同一内核）上有效。
- 独占到升级提交或回滚为止，之后别的进程照常读写。版本已是最新时不要求独占。

事务：拿到独占之后再读版本号、执行各步、写新版本号，最后一起提交。
- 必须显式开启：pysqlite 只在第一条 INSERT / UPDATE 之前才隐式开事务，之前读到的版本号不受保护，
  两个进程同时打开旧库时，后到的会带着过时的版本号把数据再换算一遍。
- 改表结构的步骤本身幂等；换算数据的步骤（版本 3）**不幂等**，全靠「改数据与改版本号同一事务」：
  中途被打断则两样一起回滚，下次启动从头重跑，不会换算两次。

版本：
- 0：P1 的库，或 P2 地基阶段建出来的库（没有版本号）；也可能是全新的空库。
- 1：补齐 P2 的五张表（强平桶、哨兵事件、计算器状态、推送投递记录、交割日痛点历史）与索引。
- 2：`sentinel_events.backfilled`（重建 / 补算期产生的历史事件的标记）。
- 3：`oi_snaps` 统一成单边口径：Bybit 与 Hyperliquid 的历史行原来存的是多空两侧之和，`oi_base` 与
  `oi_usd` 都 ÷ 2；币安、OKX 本来就是单边，不动。由旧口径算出的套单状态靠
  `runtime.p2.states.CALC_REVISION` 重建。
- 4：新增 `taker_hours`（官方小时主动买卖量）与 `trade_fill_batches`（成交回补的批次记录）两张表，
  已有各表不动。

库的版本比代码新（降级运行）时拒绝启动，避免旧代码按旧结构读写新库。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from sqlalchemy import Connection, Engine, inspect
from sqlalchemy.exc import OperationalError

from common.logging import get_logger
from market.storage import StorageError
from market.storage import models_p2 as _models_p2  # 仅为把 P2 的表登记进 Base.metadata
from market.storage import models_p6 as _models_p6  # 同上，P6 的表
from market.storage.models import Base

__all__ = ["SCHEMA_VERSION", "Migration", "migrate", "schema_version"]

_log = get_logger(__name__)
_P2_TABLES: Final = _models_p2.__all__
_P6_TABLES: Final = _models_p6.__all__
_SQLITE: Final = "sqlite"
_PRIMARY_CODE_MASK: Final = 0xFF
"""SQLite 扩展错误码的低 8 位是主错误码（`SQLITE_BUSY_SNAPSHOT` 等都归到 `SQLITE_BUSY`）。"""
_EVENTS_TABLE: Final = "sentinel_events"
_BACKFILLED_COLUMN: Final = "backfilled"
_TWO_SIDED_OI_VENUES: Final = ("bybit", "hyperliquid")
"""版本 3 之前存的是双边 OI 的场所。迁移是历史事实，这里写死，不随采集器代码变。"""


@dataclass(frozen=True, slots=True)
class Migration:
    """一步迁移：把库升到 `version`。

    `apply` 在 `migrate` 开好的事务里执行，不许自己提交。改表结构的步骤必须幂等；换算数据的步骤
    做不到幂等，靠与版本号同一事务提交来保证只执行一次。
    """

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


def _halve_two_sided_oi(conn: Connection) -> None:
    """Bybit / Hyperliquid 的 OI 历史由双边折成单边。**不幂等**，见模块说明的「事务」一节。"""
    halved: dict[str, int] = {}
    for venue in _TWO_SIDED_OI_VENUES:
        result = conn.exec_driver_sql(
            "UPDATE oi_snaps SET oi_base = oi_base / 2.0, oi_usd = oi_usd / 2.0 WHERE venue = ?",
            (venue,),
        )
        halved[venue] = int(result.rowcount)
    _log.info("oi_history_halved", rows=halved)


MIGRATIONS: Final[tuple[Migration, ...]] = (
    Migration(1, "p2_tables", _create_missing_tables),
    Migration(2, "sentinel_events_backfilled", _add_backfilled_column),
    Migration(3, "oi_single_sided", _halve_two_sided_oi),
    Migration(4, "p6_tables", _create_missing_tables),
)
SCHEMA_VERSION: Final = MIGRATIONS[-1].version
"""当前代码对应的表结构版本。"""


def schema_version(conn: Connection) -> int:
    """库里记录的表结构版本；没记过为 0。"""
    return int(conn.exec_driver_sql("PRAGMA user_version").scalar_one())


def _set_version(conn: Connection, version: int) -> None:
    conn.exec_driver_sql(f"PRAGMA user_version = {int(version)}")


def _is_busy(exc: OperationalError) -> bool:
    code = getattr(exc.orig, "sqlite_errorcode", None)
    return code is not None and code & _PRIMARY_CODE_MASK == sqlite3.SQLITE_BUSY


def _begin_exclusive(conn: Connection) -> None:
    """开启写事务并独占整个库，直到事务结束；等锁的上限是连接的 `busy_timeout`。

    等到超时还有别的进程开着库时：它若刚把库升到当前版本（两个新版进程同时启动），不再需要独占，
    直接返回；否则拒绝。

    Raises:
        StorageError: 别的进程还开着这个版本落后的库。
    """
    # 独占模式只影响「开事务时拿哪种锁」，拿到之后立刻改回：锁随事务结束释放，不会带进常驻进程。
    # 前提是这个连接已经以普通模式读过库（`migrate` 先读了版本号），否则 WAL 下改不回来。
    conn.exec_driver_sql("PRAGMA locking_mode=EXCLUSIVE")
    try:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    except OperationalError as exc:
        if not _is_busy(exc):
            raise
        found = schema_version(conn)
        if found >= SCHEMA_VERSION:
            _log.info("db_upgraded_elsewhere", version=found)
            return
        _log.error("db_upgrade_blocked", found=found, supported=SCHEMA_VERSION)
        raise StorageError(
            f"数据库表结构版本 {found} 要先升级到 {SCHEMA_VERSION}，但还有别的进程开着它"
            "（多半是旧版行情服务）。它不会察觉升级，会继续写入旧口径的数据，所以这次没有升级，"
            "库也没有改动。请先停掉那个进程，再重新执行"
        ) from exc
    finally:
        conn.exec_driver_sql("PRAGMA locking_mode=NORMAL")


def migrate(engine: Engine) -> int:
    """把库升级到 `SCHEMA_VERSION`，返回升级前的版本。

    非 SQLite 后端没有 `user_version`，只做「补建缺的表」。

    Raises:
        StorageError: 库的版本比代码新；或版本落后、但还有别的进程开着它。
        sqlalchemy.exc.SQLAlchemyError: 迁移语句执行失败（由调用方统一转换）。
    """
    if engine.dialect.name != _SQLITE:
        with engine.begin() as conn:
            _create_missing_tables(conn)
        return SCHEMA_VERSION
    with engine.begin() as conn:
        if schema_version(conn) < SCHEMA_VERSION:
            _begin_exclusive(conn)
        before = schema_version(conn)  # 再读一次：可能刚被另一个进程升级过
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
