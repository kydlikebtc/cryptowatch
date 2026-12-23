"""全仓测试的公共夹具：每条测试都从同样的日志状态开始，结果与执行顺序无关。"""

from __future__ import annotations

import logging

import pytest

# 各服务的命令行入口会把它调到 WARNING（避免把完整网址写进日志），是进程级的改动。
_LOGGERS_CHANGED_BY_ENTRY_POINTS = ("httpx",)


@pytest.fixture(autouse=True)
def _fresh_log_levels() -> None:
    """在测试开始前重置，不在结束后还原：模块级夹具里跑过入口的，还原只会留住改过的值。"""
    for name in _LOGGERS_CHANGED_BY_ENTRY_POINTS:
        logging.getLogger(name).setLevel(logging.NOTSET)
