"""第 3 版：成交明细换成省地方的结构（P6 规格 4.4）。新旧结构的差别见 `chain.storage.models_fills`。

几百万行一次搬完要占几秒钟写锁、写出和库一样大的 WAL，所以拆成三段，断在哪一段都能重跑接上：
1. `start`：旧表改名、建新表、版本号升到 3，一个事务。从这一刻起旧程序拒绝打开，不会写坏半新的库；
2. `finish`：一批一个事务地搬（写新表 + 删旧表），搬空了删掉旧表。行要么在旧表要么在新表；
3. `chain.storage.compact.reclaim_space`：把空出来的地方还给系统。

开始之前先确认没有别的进程连着这个库、磁盘够用；不满足就拒绝，此时库还没有任何改动。
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any, Final

from sqlalchemy import Connection, inspect

from chain.errors import StorageError
from chain.storage import compact, models_fills
from chain.storage.db import Db
from chain.storage.hl_fills import ensure_address
from chain.storage.models import Base, table_of
from common.logging import get_logger

__all__ = ["VERSION", "check_ready", "finish", "is_unfinished", "start"]

_log = get_logger(__name__)
VERSION: Final = 3
_TABLE: Final = "hl_fills"
_OLD: Final = "hl_fills_v2"
_OLD_INDEXES: Final = ("ix_hl_fills_address_ts_ms", "ix_hl_fills_ts_ms")
_KEPT: Final = (
    "ts_ms, tid, symbol, price, size_base, side, dir, start_position_base, closed_pnl_usd, "
    "fee_usd, crossed, oid, liq_user, liq_method"
)
_BATCH_ROWS: Final = 20_000
"""一个事务最多搬多少行：约 0.1 秒、10 MB WAL。"""
_LOG_EVERY_ROWS: Final = 500_000
_SAVED_PER_ROW: Final = 220
"""一行明细至少省下多少字节（真实库实测 284），用来估计新库多大。"""
_ALONE_TIMEOUT_S: Final = 5.0
_ALONE_RETRY_S: Final = 0.1


# ---------------------------------------------------------------- 开始之前


def check_ready(db: Db) -> None:
    """确认能开始：没有旧明细就不用查。

    Raises:
        StorageError: 别的进程正连着这个库，或磁盘余量不够；库没有任何改动。
    """
    path = db.path
    rows, (used, idle) = db.read(
        "fills_v3_check", lambda conn: (_old_rows(conn), compact.used_bytes(conn))
    )
    if not rows or path is None:
        return
    need = (used - rows * _SAVED_PER_ROW) * compact.VACUUM_FACTOR + compact.MARGIN_BYTES
    free = compact.free_disk_bytes(path)
    _log.info("fills_v3_check", rows=rows, used_bytes=used, idle_bytes=idle, need_bytes=need,
              free_bytes=free)  # fmt: skip
    if free < need:
        _log.error("fills_v3_refused", reason="disk", need_bytes=need, free_bytes=free)
        raise StorageError(
            f"chain.db 升级到第 {VERSION} 版要 {_mib(need)} MiB 磁盘余量，现有 {_mib(free)} MiB，"
            f"还差 {_mib(need - free)} MiB；腾出空间再启动，库没有改动"
        )
    _wait_until_alone(db, path)


def _old_rows(conn: Connection) -> int:
    if not _has_old_layout(conn):
        return 0
    return int(conn.exec_driver_sql(f"SELECT count(*) FROM {_TABLE}").scalar_one())  # noqa: S608


def _mib(size: int) -> int:
    return -(-size // (1024 * 1024))


def _wait_until_alone(db: Db, path: Path) -> None:
    """等别的连接都关掉；别的进程抢先开始了同一个升级时也放行，后面各步会重新看进度。"""
    deadline = time.monotonic() + _ALONE_TIMEOUT_S
    while True:
        db.dispose()  # 自己的连接池也算「别的连接」，也别挡着另一个同样在等的进程
        try:
            with compact.exclusive(path):
                return
        except sqlite3.Error as exc:
            if not compact.is_busy(exc):
                raise StorageError(f"chain.db 无法独占打开: {exc}") from exc
        if not db.read("fills_v3_check", _has_old_layout):
            return
        db.dispose()
        if time.monotonic() >= deadline:
            _log.error("fills_v3_refused", reason="busy", waited_s=_ALONE_TIMEOUT_S)
            raise StorageError(
                f"另有进程正开着 chain.db，升级到第 {VERSION} 版要独占；先停掉它"
                "（多半是旧版的链上服务）再启动，库没有改动"
            )
        time.sleep(_ALONE_RETRY_S)


# ---------------------------------------------------------------- 升级


def _has_old_layout(conn: Connection) -> bool:
    """`hl_fills` 是不是还存着整条地址的旧结构。"""
    columns = conn.exec_driver_sql(f"PRAGMA table_info({_TABLE})")
    return "address" in {column.name for column in columns}


def start(conn: Connection) -> None:
    """把旧表挪到一边、建出新表（迁移步骤，与版本号在同一个事务里）。新库本来就是新结构，不动。"""
    if not _has_old_layout(conn):
        return
    for name in _OLD_INDEXES:  # 先删索引：腾出来的页正好给新表用，搬的时候文件不变大
        conn.exec_driver_sql(f"DROP INDEX IF EXISTS {name}")
    conn.exec_driver_sql(f"ALTER TABLE {_TABLE} RENAME TO {_OLD}")
    tables = [table_of(getattr(models_fills, name)) for name in models_fills.__all__]
    Base.metadata.create_all(conn, tables=tables)
    compact.request_reclaim(conn)


def is_unfinished(conn: Connection) -> bool:
    """旧表还在，说明上次搬到一半断了。"""
    return inspect(conn).has_table(_OLD)


def finish(db: Db) -> int:
    """把旧表剩下的行全部搬完，返回这次搬了多少行；没有旧表就什么都不做。

    Raises:
        StorageError: 写库失败；已经搬完的批次不受影响，下次接着搬。
    """
    started_s, total, slowest_ms = time.monotonic(), 0, 0
    while True:
        batch_s = time.monotonic()
        moved = db.write("fills_v3_move", _move_batch)
        if moved is None:
            break
        slowest_ms = max(slowest_ms, round((time.monotonic() - batch_s) * 1000))
        if (total + moved) // _LOG_EVERY_ROWS > total // _LOG_EVERY_ROWS:
            _log.info("fills_v3_moving", moved=total + moved)
        total += moved
    if total:
        _log.info("fills_v3_moved", rows=total, slowest_batch_ms=slowest_ms,
                  took_ms=round((time.monotonic() - started_s) * 1000))  # fmt: skip
    return total


def _move_batch(conn: Connection) -> int | None:
    """搬一批：一个地址，行太多的再按 `tid` 分段。旧表空了就删掉；已经没有旧表返回 None。"""
    if not is_unfinished(conn):
        return None
    run = conn.exec_driver_sql
    address = run(f"SELECT address FROM {_OLD} ORDER BY address LIMIT 1").scalar()  # noqa: S608
    if address is None:
        run(f"DROP TABLE {_OLD}")
        return 0
    key = ensure_address(conn, address).id
    where: str = "address = ?"
    args: tuple[Any, ...] = (address,)
    bound = run(
        f"SELECT tid FROM {_OLD} WHERE {where} ORDER BY tid LIMIT 1 OFFSET {_BATCH_ROWS}",  # noqa: S608
        args,
    ).scalar()
    if bound is not None:
        where, args = f"{where} AND tid < ?", (address, bound)
    run(
        f"INSERT INTO {_TABLE} (addr_id, {_KEPT}) "  # noqa: S608
        f"SELECT ?, {_KEPT} FROM {_OLD} WHERE {where} ORDER BY ts_ms, tid",
        (key, *args),
    )
    return int(run(f"DELETE FROM {_OLD} WHERE {where}", args).rowcount)  # noqa: S608
