"""`chain.db` 的存储实现（规格 5.4）。运行时只用 `open_store`。"""

from __future__ import annotations

from chain.ports import ChainStore
from chain.storage.engine import open_db
from chain.storage.migrate import migrate
from chain.storage.repo import ChainRepo

__all__ = ["open_store"]


def open_store(db_url: str) -> ChainStore:
    """打开（必要时建库并逐级迁移）`chain.db`。

    版本号用 `PRAGMA user_version`，只增不删；库的版本比代码新时拒绝打开。

    Raises:
        chain.errors.StorageError: 路径不可写、迁移失败、或版本过新。
    """
    db = open_db(db_url)
    try:
        migrate(db)
    except Exception:
        db.dispose()  # 打开失败时不留连接
        raise
    return ChainRepo(db)
