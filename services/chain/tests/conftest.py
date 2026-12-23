"""chain 测试共用：每个用例结束后还原进程级日志状态。

命令入口会配置全局日志（JSON 处理器、把 httpx 调到 WARNING）。不还原的话，同一进程里后面的用例——
包括别的服务的——就收不到 httpx 的请求日志。
"""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest

_TOUCHED = (None, "httpx")  # None 是根日志器


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    """记下日志器的级别与处理器，用例跑完放回去。"""
    before = [
        (logger, logger.level, list(logger.handlers))
        for logger in (logging.getLogger(name) for name in _TOUCHED)
    ]
    yield
    for logger, level, handlers in before:
        logger.setLevel(level)
        logger.handlers[:] = handlers
