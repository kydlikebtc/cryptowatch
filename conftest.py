"""全仓测试的公共夹具：每条测试都从同样的日志状态开始，结果与执行顺序无关。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Final

import pytest

_ROOT: Final = Path(__file__).resolve().parent
_OWN_PACKAGES: Final = frozenset(
    init.parent.name
    for group in ("packages", "services")
    for init in (_ROOT / group).glob("*/src/*/__init__.py")
)
"""本仓库的顶层包名；它们的日志器都以包名开头。"""


def _may_be_changed_by_entry_points(name: str) -> bool:
    return name == "httpx" or name.partition(".")[0] in _OWN_PACKAGES


@pytest.fixture(autouse=True)
def _fresh_log_levels() -> None:
    """命令行入口会调高某些日志器的级别（免得刷屏或打出完整网址），是进程级的改动。

    按包名全部重置，不逐个登记：漏登记一个，只有在特定的分片顺序下才会失败。
    在测试开始前重置，不在结束后还原：模块级夹具里跑过入口的，还原只会留住改过的值。
    """
    for name, logger in list(logging.Logger.manager.loggerDict.items()):
        if (
            isinstance(logger, logging.Logger)
            and logger.level != logging.NOTSET
            and _may_be_changed_by_entry_points(name)
        ):
            logger.setLevel(logging.NOTSET)
