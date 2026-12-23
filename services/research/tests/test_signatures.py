"""`research` 的签名锁：并行开发的模块都依赖这些签名、命令与表结构。

这里失败说明有人改了接口——改回去，不要改锁文件；确实必须偏离时在交付报告里写明原因，
由集成方重新生成（见 `research_lock` 的模块文档）。
"""

from __future__ import annotations

import importlib
import inspect
import json
import pkgutil
from typing import Any

import pytest

import research

from . import research_lock

LOCK: dict[str, Any] = json.loads(research_lock.LOCK_PATH.read_text(encoding="utf-8"))
CURRENT = research_lock.snapshot()
UNLOCKED = {"research.__main__", "research.storage.models"}
"""入口没有接口；表结构单独锁在 `tables` 里。"""


def _free_to_add(name: str) -> bool:
    """实现方可以自由新增的模块：各来源的采集器，以及下划线开头的内部辅助模块。"""
    return name.startswith("research.collectors.") or name.rsplit(".", 1)[-1].startswith("_")


@pytest.mark.parametrize("module", research_lock.MODULES)
def test_public_interface_is_locked(module: str) -> None:
    assert CURRENT["modules"][module] == LOCK["modules"][module]


@pytest.mark.parametrize("section", ["commands", "tables"])
def test_commands_and_tables_are_locked(section: str) -> None:
    assert CURRENT[section] == LOCK[section]


def test_lock_covers_every_public_module() -> None:
    found = {
        info.name
        for info in pkgutil.walk_packages(research.__path__, prefix="research.")
        if not info.ispkg
    }
    missing = found - set(research_lock.MODULES) - UNLOCKED
    assert {name for name in missing if not _free_to_add(name)} == set()


@pytest.mark.parametrize("module_name", research_lock.MODULES)
def test_everything_public_is_documented(module_name: str) -> None:
    module = importlib.import_module(module_name)
    assert inspect.getdoc(module)
    for name in module.__all__:
        item = getattr(module, name)
        if inspect.isclass(item) or inspect.isfunction(item):
            assert inspect.getdoc(item), f"{module_name}.{name} 缺 docstring"
