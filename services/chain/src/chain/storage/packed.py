"""压缩存储的大段文本：写入时压、读出时解，用起来就是普通字符串列。

计算器状态动辄几百 KB，又是每分钟整份重写一次，不压缩的话每天往 WAL 里写两个多 GB。里面是数字与
地址的 JSON，最快一档就能压到四分之一左右，几毫秒。

存成二进制的是压缩过的，存成文本的是原文（短的，以及升级之前写下的），两种都读得出。
"""

from __future__ import annotations

import zlib
from typing import Any, Final

from sqlalchemy import Dialect, String
from sqlalchemy.types import TypeDecorator

from chain.errors import StorageError
from common.logging import get_logger

__all__ = ["PackedText"]

_log = get_logger(__name__)
_MIN_CHARS: Final = 4096
"""短于一页的不压：省不出地方。"""
_LEVEL: Final = 1
"""最快一档：更高的档位多花几倍时间，只再小一成。"""


class PackedText(TypeDecorator[str]):
    """文本列；够长的压缩后存成二进制。不能在 SQL 里对它的内容做比较或查找。"""

    impl = String
    cache_ok = True

    def process_bind_param(self, value: str | None, _dialect: Dialect) -> Any:
        if value is None or len(value) < _MIN_CHARS:
            return value
        return zlib.compress(value.encode(), _LEVEL)

    def process_result_value(self, value: Any, _dialect: Dialect) -> str | None:
        if not isinstance(value, bytes):
            return None if value is None else str(value)
        try:
            return zlib.decompress(value).decode()
        except (zlib.error, UnicodeDecodeError) as exc:
            _log.exception("packed_text_corrupt", bytes=len(value), error=type(exc).__name__)
            raise StorageError("库里的一段压缩文本已损坏，解不开") from exc
