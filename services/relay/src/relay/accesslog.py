"""写入口的访问日志：成功的请求不打，失败的照打。

实时价每秒推一次，它的访问日志曾占中继日志的三分之一，会把真正的错误挤出轮转上限。
几个服务共用 uvicorn 的同一个访问日志器，`uvicorn.Config(access_log=False)` 会把公开口的
也一起关掉，所以在那个日志器上按请求过滤。
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Final

__all__ = ["quiet_ingest_access"]

_ACCESS_LOGGER: Final = "uvicorn.access"
_INGEST_PREFIX: Final = "/ingest/"
_FIRST_ERROR_STATUS: Final = 400


class _DropIngestSuccess(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        """uvicorn 的参数依次是：来源、方法、路径、协议版本、状态码；认不出来的一律保留。"""
        match record.args:
            case (_, "POST", str(path), _, int(status)):
                return not path.startswith(_INGEST_PREFIX) or status >= _FIRST_ERROR_STATUS
            case _:
                return True


@contextmanager
def quiet_ingest_access(*, enabled: bool) -> Iterator[None]:
    """在此期间不打写入口成功请求的访问日志；退出时还原。`enabled=False` 什么都不做。"""
    if not enabled:
        yield
        return
    logger, dropper = logging.getLogger(_ACCESS_LOGGER), _DropIngestSuccess()
    logger.addFilter(dropper)
    try:
        yield
    finally:
        logger.removeFilter(dropper)
