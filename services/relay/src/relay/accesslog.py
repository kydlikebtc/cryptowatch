"""访问日志：写入口与读块接口里成功的请求不打，失败的照打。

实时价每秒推一次；每个打开的页面每分钟读十几次块，大多是 304。这两类的访问日志占中继日志的
大部分，会把真正的错误挤出轮转上限，所以各有一个默认关闭的开关。
几个服务共用 uvicorn 的同一个访问日志器，`uvicorn.Config(access_log=False)` 会把别的接口的
也一起关掉，所以在那个日志器上按请求过滤。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Final

__all__ = ["quiet_blocks_access", "quiet_ingest_access"]

_ACCESS_LOGGER: Final = "uvicorn.access"
_INGEST_PREFIX: Final = "/ingest/"
_BLOCKS_PREFIX: Final = "/api/blocks/"
_FIRST_ERROR_STATUS: Final = 400
_BLOCK_READ_OK: Final = frozenset({200, 304})

type _IsRoutine = Callable[[str, str, int], bool]


def _is_ingest_success(method: str, path: str, status: int) -> bool:
    return method == "POST" and path.startswith(_INGEST_PREFIX) and status < _FIRST_ERROR_STATUS


def _is_block_read(method: str, path: str, status: int) -> bool:
    return method == "GET" and path.startswith(_BLOCKS_PREFIX) and status in _BLOCK_READ_OK


class _DropRoutine(logging.Filter):
    def __init__(self, is_routine: _IsRoutine) -> None:
        super().__init__()
        self._is_routine = is_routine

    def filter(self, record: logging.LogRecord) -> bool:
        """uvicorn 的参数依次是：来源、方法、路径、协议版本、状态码；认不出来的一律保留。"""
        match record.args:
            case (_, str(method), str(path), _, int(status)):
                return not self._is_routine(method, path, status)
            case _:
                return True


@contextmanager
def _dropping(is_routine: _IsRoutine, *, enabled: bool) -> Iterator[None]:
    if not enabled:
        yield
        return
    logger, dropper = logging.getLogger(_ACCESS_LOGGER), _DropRoutine(is_routine)
    logger.addFilter(dropper)
    try:
        yield
    finally:
        logger.removeFilter(dropper)


@contextmanager
def quiet_ingest_access(*, enabled: bool) -> Iterator[None]:
    """在此期间不打写入口成功请求的访问日志；退出时还原。`enabled=False` 什么都不做。"""
    with _dropping(_is_ingest_success, enabled=enabled):
        yield


@contextmanager
def quiet_blocks_access(*, enabled: bool) -> Iterator[None]:
    """在此期间不打读块成功（200 与 304）的访问日志；退出时还原。`enabled=False` 什么都不做。

    401、404、503（还没有数据）等照打：它们说明会话、块名或推送出了问题。
    """
    with _dropping(_is_block_read, enabled=enabled):
        yield
