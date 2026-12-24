"""存储层的异常。单独成文件：迁移、引擎与仓储都要用，互相导入会成环。"""

from __future__ import annotations

__all__ = ["StorageError"]


class StorageError(Exception):
    """数据库不可用、表结构版本不支持，或写入违反约束。"""
