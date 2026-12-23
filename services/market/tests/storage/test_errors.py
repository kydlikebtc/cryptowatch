"""存储层的异常类型（地基阶段定稿；仓储实现由并行阶段补上）。"""

from __future__ import annotations

import market.storage as storage
from market.storage import StorageError


def test_storage_error_is_a_plain_exception() -> None:
    assert issubclass(StorageError, Exception)
    assert storage.__all__ == ["StorageError"]
    assert str(StorageError("数据库不可用")) == "数据库不可用"
