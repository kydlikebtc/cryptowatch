"""库文件能不能写：启动时的写探测，以及权限类错误的识别与提示（各服务共用）。

建表和迁移在表都齐的时候只读不写，所以光看初始化成功与否，发现不了「文件写不进」——典型情形是
以 root 身份恢复备份之后忘了改属主：服务照常启动、探活正常，但什么都存不下来。

本模块依赖 SQLAlchemy，所以不从 `common` 顶层导出：只用日志、时钟、签名的包不必加载它。
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Final

from sqlalchemy import Engine
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import OperationalError

from common.logging import get_logger

__all__ = ["ACCESS_HINT", "access_context", "access_note", "is_access_denied", "probe_write"]

_log = get_logger(__name__)

# 只读期间新建的 -wal / -shm 会沿用主文件的权限位，只改主文件还是写不进。
ACCESS_HINT: Final = "检查文件属主/权限（容器以 uid 10001 运行），同目录的 -wal、-shm 也要一起改"

_SQLITE: Final = "sqlite"
_MEMORY_NAMES: Final = (None, "", ":memory:")
_PRIMARY_CODE_MASK: Final = 0xFF
_ACCESS_CODES: Final = frozenset(
    {sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_PERM}
)
# 只发 BEGIN IMMEDIATE 不够：主文件只读时 SQLite 把它降级成读事务、照样成功，写页时才报错。
_PROBE_STATEMENTS: Final = ("BEGIN IMMEDIATE", "CREATE TABLE _write_probe (x INTEGER)")


def _primary_code(exc: BaseException) -> int | None:
    """SQLite 的主错误码；`exc` 可以是驱动的原始异常，也可以是 SQLAlchemy 包过的。"""
    code = getattr(getattr(exc, "orig", exc), "sqlite_errorcode", None)
    return None if code is None else code & _PRIMARY_CODE_MASK


def is_access_denied(exc: BaseException) -> bool:
    """是不是「文件打不开或只读」一类的错误（而不是损坏、锁冲突、磁盘满）。"""
    return isinstance(exc, PermissionError) or _primary_code(exc) in _ACCESS_CODES


def probe_write(engine: Engine) -> None:
    """真的写一下再回滚，不留痕迹。写锁正被别的进程占着时算可写；非 SQLite 不探测。

    Raises:
        SQLAlchemyError: 库写不进。
    """
    if engine.dialect.name != _SQLITE:
        return
    try:
        _write_and_roll_back(engine)
    except sqlite3.Error as exc:
        if _primary_code(exc) != sqlite3.SQLITE_BUSY:
            raise OperationalError("; ".join(_PROBE_STATEMENTS), None, exc) from exc
        # 文件只读会先于锁冲突报出来，所以走到这里说明能写，只是别的进程正占着写锁。
        _log.info("db_write_probe_busy", database=engine.url.database)


def _write_and_roll_back(engine: Engine) -> None:
    # 走驱动的原始连接：有的引擎挂了 begin 事件自己发 BEGIN，经 SQLAlchemy 会变成事务里再开事务。
    with closing(engine.raw_connection()) as raw:
        try:
            with closing(raw.cursor()) as cursor:
                for statement in _PROBE_STATEMENTS:
                    cursor.execute(statement)
        finally:
            raw.rollback()


def _describe_files(url: URL) -> dict[str, str]:
    """库文件、同名的 -wal / -shm 与所在目录的属主和权限位；看不到的略过。"""
    if url.get_backend_name() != _SQLITE or url.database in _MEMORY_NAMES:
        return {}
    main = Path(str(url.database))
    found: dict[str, str] = {}
    for item in (main.parent, main, *(Path(f"{main}{suffix}") for suffix in ("-wal", "-shm"))):
        try:
            stat = item.stat()
        except OSError:
            continue
        name = "." if item == main.parent else item.name
        found[name] = f"uid={stat.st_uid} mode={oct(stat.st_mode & 0o777)}"
    return found


def access_context(exc: BaseException, url: str | URL) -> dict[str, object]:
    """权限类故障要写进日志的上下文：怎么查、进程是谁、文件是谁的；别的故障返回空。"""
    if not is_access_denied(exc):
        return {}
    files = _describe_files(make_url(url))
    return {"hint": ACCESS_HINT, "process_uid": os.geteuid(), "files": files}


def access_note(exc: BaseException) -> str:
    """接在报错文案后面的提示；别的故障返回空串。"""
    return f"，{ACCESS_HINT}" if is_access_denied(exc) else ""
