"""以只读方式打开行情库并核对读契约。

三层保证不写入：URI 的 `mode=ro`（主文件以只读方式打开）、`PRAGMA query_only`、容器里的只读挂载。

行情库是 WAL 模式，SQLite 读它时需要旁边的 `-wal` / `-shm` 两个文件（已用两个进程实测）：
- 目录只读（容器里的只读挂载）且 market 在运行：三个文件都以只读方式打开，能读到最新数据；
- 目录只读且 market 已停：它关库时留着那两个文件（见 `common.sqlitewal`），照样能读到停下前的数据；
- 目录只读且那两个文件不在（刚从备份恢复、或被别的程序最后一个关库）：这里建不出来，打开失败
  （`SQLITE_READONLY_DIRECTORY`）→ 判为不可用，market 起来后下一次读取自动恢复；
- 目录可写：两个文件会以读写方式打开（登记读标记，用来和写方的 checkpoint 协调），主文件仍只读。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Final
from urllib.parse import quote

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from chain.marketdb.schema import MIN_USER_VERSION, REQUIRED_COLUMNS

__all__ = [
    "UnavailableError",
    "describe",
    "is_recovery_race",
    "market_db_path",
    "open_readonly",
]

_MEMORY_NAMES: Final = (None, "", ":memory:")
_NEEDS_WRITER: Final = frozenset({"SQLITE_READONLY_DIRECTORY", "SQLITE_READONLY_CANTINIT"})
"""目录只读、又没有写方在场时的两个错误码。"""


class UnavailableError(Exception):
    """行情库现在用不了；消息是给人看的原因，**不含路径**（健康条目会进对外的块）。"""


def market_db_path(db_url: str | None) -> Path:
    """`CHAIN_MARKET_DB_URL` → 文件路径。

    Raises:
        UnavailableError: 没有配置、不是合法地址、或不是 SQLite 文件库。
    """
    if not db_url:
        raise UnavailableError("没有配置行情库地址，不读取行情数据")
    try:
        url = make_url(db_url)
    except ArgumentError as exc:
        raise UnavailableError("行情库地址不是合法的数据库 URL") from exc
    if url.get_backend_name() != "sqlite" or url.database in _MEMORY_NAMES:
        raise UnavailableError("行情库地址必须指向一个 SQLite 文件")
    return Path(str(url.database)).absolute()


def describe(exc: sqlite3.Error) -> str:
    """驱动异常 → 简短原因：错误码名字加上能直接指导处理的说明。"""
    name = getattr(exc, "sqlite_errorname", None) or type(exc).__name__
    if name in _NEEDS_WRITER:
        return f"行情服务没有在运行，而且行情库所在目录只读，暂时打不开（{name}）"
    return str(name)


def is_recovery_race(exc: BaseException) -> bool:
    """读方正好撞上写方在改写 WAL 索引头。

    可写的读方会由 SQLite 自己等写方写完；只读的拿不到恢复所需的锁，直接报这个错。写方在场时重读一次
    就好；一直报则是写方被杀、库真的需要恢复。
    """
    cause = exc if isinstance(exc, sqlite3.Error) else exc.__cause__
    return getattr(cause, "sqlite_errorname", None) == "SQLITE_READONLY_RECOVERY"


def _check_contract(conn: sqlite3.Connection) -> int:
    """核对版本与列，返回库的版本号。"""
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version < MIN_USER_VERSION:
        raise UnavailableError(f"行情库结构版本 {version} 低于要求的 {MIN_USER_VERSION}")
    missing = [
        f"{table}.{column}"
        for table, columns in REQUIRED_COLUMNS.items()
        for column in sorted(set(columns) - _columns(conn, table), key=columns.index)
    ]
    if missing:
        raise UnavailableError(f"行情库缺少约定的列: {', '.join(missing)}")
    return version


def _columns(conn: sqlite3.Connection, table: str) -> frozenset[str]:
    rows = conn.execute("SELECT name FROM pragma_table_info(?)", (table,)).fetchall()
    return frozenset(str(row[0]) for row in rows)


def open_readonly(path: Path, busy_timeout_s: float) -> tuple[sqlite3.Connection, int]:
    """只读打开并核对契约，返回（连接, 库的版本号）。连接处于自动提交模式，由调用方关闭。

    Raises:
        UnavailableError: 文件不存在、打不开、版本过低或缺列。
        sqlite3.OperationalError: 库被别的进程独占，忙等待超时——库本身没问题，只是这次没读成。
    """
    if not path.is_file():
        raise UnavailableError("行情库文件不存在")
    uri = f"file:{quote(str(path))}?mode=ro"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=busy_timeout_s, isolation_level=None)
        conn.execute("PRAGMA query_only = ON").close()
        return conn, _check_contract(conn)
    except (sqlite3.Error, UnavailableError) as exc:
        if conn is not None:
            conn.close()
        if isinstance(exc, UnavailableError) or _is_busy(exc):
            raise
        raise UnavailableError(f"行情库打不开: {describe(exc)}") from exc


def _is_busy(exc: sqlite3.Error) -> bool:
    return str(getattr(exc, "sqlite_errorname", "")).startswith("SQLITE_BUSY")
