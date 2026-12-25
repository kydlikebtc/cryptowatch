"""关库时留下 `-wal` 与 `-shm`，让别的服务从只读挂载里随时能打开库（market.db 与 chain.db 用它）。

WAL 库只读打开也要用到这两个文件。默认情况下最后一个连接关闭时 SQLite 会把它们删掉，而只读的目录里
建不出来，于是写方一停，读方就打不开了。`SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE` 的实测结果（chmod 出来的
只读目录与容器的只读挂载，SQLite 3.53 与 3.40）：

- 设了它，关库时不做检查点，两个文件都不删；进程被硬退出时也是都在。两种情形只读打开都能读到
  全部数据。
- `-wal` 截成空文件同样读得到；两个文件缺了任何一个都打不开。
- 它只管设了它的那个连接。别的程序最后一个关库（例如 sqlite3 命令行）照样会删。

不做检查点有个副作用：主文件里可能缺着最后一段数据，停服后只拷主文件会拷到不完整的库。所以写方在
连接关闭前自己把 `-wal` 合并回主文件并截空，留下的就是「完整的主文件 + 两个附属文件」。

本模块依赖 SQLAlchemy，所以和 `dbaccess` 一样不从 `common` 顶层导出。
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Final

from sqlalchemy import Engine, event

from common.dbaccess import is_access_denied
from common.logging import get_logger

__all__ = ["checkpoint", "keep_wal_files"]

_log = get_logger(__name__)
_MEMORY_NAMES: Final = (None, "", ":memory:")
_TRUNCATE: Final = "PRAGMA wal_checkpoint(TRUNCATE)"
_STARTUP_WAIT_MS: Final = 1000
"""检查点最多等别的连接多久。等不到只是 `-wal` 暂时大一些，不值得拖住启动。"""


def _wal_bytes(engine: Engine) -> int:
    """`-wal` 的大小；内存库、没有这个文件时为 0。"""
    database = engine.url.database
    if database in _MEMORY_NAMES:
        return 0
    try:
        return Path(f"{database}-wal").stat().st_size
    except OSError:
        return 0


def _fold(engine: Engine, dbapi_connection: Any, *, reason: str, wait_ms: int) -> bool:
    """把 `-wal` 合并回主文件并截空；没什么可合并、或全部合并完返回 True。不抛异常。"""
    before = _wal_bytes(engine)
    if before == 0:
        return True
    began_s = time.monotonic()
    try:
        with closing(dbapi_connection.cursor()) as cursor:
            limit_ms = cursor.execute("PRAGMA busy_timeout").fetchone()[0]
            cursor.execute(f"PRAGMA busy_timeout={int(wait_ms)}")
            try:
                busy = bool(cursor.execute(_TRUNCATE).fetchone()[0])
            finally:
                cursor.execute(f"PRAGMA busy_timeout={int(limit_ms)}")
    except sqlite3.Error as exc:
        level = _log.debug if is_access_denied(exc) else _log.warning  # 写不进由打开库的那一步报
        level("db_checkpoint_failed", database=engine.url.database, reason=reason,
              wal_bytes=before, error=type(exc).__name__, detail=str(exc))  # fmt: skip
        return False
    _log.info(
        "db_checkpoint", database=engine.url.database, reason=reason, wal_bytes=before, busy=busy,
        elapsed_ms=round((time.monotonic() - began_s) * 1000),
    )  # fmt: skip
    return not busy


def keep_wal_files(engine: Engine, *, fold_on_close: bool) -> None:
    """此后这个引擎建立的每个连接，关闭时都留下 `-wal` 与 `-shm`。要在第一次连接之前调用。

    Args:
        fold_on_close: 连接关闭前先合并一次 `-wal`。写方传 True；只读不写的用途传 False，不碰文件。
    """

    def on_connect(dbapi_connection: Any, _record: object) -> None:
        dbapi_connection.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)

    def on_close(dbapi_connection: Any, _record: object) -> None:
        _fold(engine, dbapi_connection, reason="close", wait_ms=0)

    event.listen(engine, "connect", on_connect)
    if fold_on_close:
        event.listen(engine, "close", on_close)


def checkpoint(engine: Engine, *, reason: str, wait_ms: int = _STARTUP_WAIT_MS) -> bool:
    """做一次检查点并截空 `-wal`；全部合并完返回 True。

    别的连接占着时最多等 `wait_ms`；合并不了只记日志。
    启动时调用：关库不再由 SQLite 自动合并，被硬退出的进程也来不及合并，不在这里收一次就会越积越大。
    """
    with closing(engine.raw_connection()) as raw:
        return _fold(engine, raw.driver_connection, reason=reason, wait_ms=wait_ms)
