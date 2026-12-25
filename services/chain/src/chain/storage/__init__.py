"""`chain.db` 的存储实现（规格 5.4）。运行时只用 `open_store` 与 `open_store_for_reading`。"""

from __future__ import annotations

from chain.ports import ChainStore
from chain.storage.db import Db
from chain.storage.engine import open_db
from chain.storage.migrate import migrate
from chain.storage.repo import ChainRepo

__all__ = ["open_store", "open_store_for_reading"]


def open_store(db_url: str) -> ChainStore:
    """打开（必要时建库并逐级迁移）`chain.db`。

    版本号用 `PRAGMA user_version`；库的版本比代码新时拒绝打开。从第 2 版升到第 3 版要重写最大的一张
    表，200 万行约 10 秒，期间要独占整个库（见 `chain.storage.fills_v3`）。

    Raises:
        chain.errors.StorageError: 路径或库文件不可写、版本过新、迁移失败，或不满足升级条件
            （磁盘余量不够、别的进程正开着它；库没有改动）。
    """
    return _migrated(open_db(db_url), reclaim=True)


def open_store_for_reading(db_url: str) -> ChainStore:
    """同 `open_store`，但库文件写不进也能打开：给只查不写的命令用，排查故障正需要它们。

    Raises:
        chain.errors.StorageError: 库打不开、版本过新，或版本落后而又写不进、升级不了。
    """
    return _migrated(open_db(db_url, require_write=False), reclaim=False)


def _migrated(db: Db, *, reclaim: bool) -> ChainStore:
    try:
        migrate(db, reclaim=reclaim)
    except Exception:
        db.dispose()  # 打开失败时不留连接
        raise
    return ChainRepo(db)
