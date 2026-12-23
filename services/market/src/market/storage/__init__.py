"""行情存储：SQLAlchemy + SQLite（`MARKET_DB_URL`），实现 `market.ports.Store`。

并行阶段在本目录补 `models.py`（表定义）与 `repo.py`（`MarketRepo`，实现 `Store` 的全部方法）。
"""

from __future__ import annotations

__all__ = ["StorageError"]


class StorageError(Exception):
    """数据库不可用、URL 非法或读写失败。"""
