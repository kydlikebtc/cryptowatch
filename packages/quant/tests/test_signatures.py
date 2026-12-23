"""`quant` 的签名锁：后面十多个并行模块都依赖这些签名，谁也不许顺手改。

这里失败说明有人改了签名、字段、取值集合、序列名或因子参数——改回去，不要改锁文件。
确实必须偏离时，在交付报告里写明原因，由集成方重新生成（见 `quant_lock` 的模块文档）。
"""

from __future__ import annotations

import importlib
import inspect
import json
import pkgutil
from typing import Any

import pytest

import quant

from . import quant_lock

LOCK: dict[str, Any] = json.loads(quant_lock.LOCK_PATH.read_text(encoding="utf-8"))
CURRENT = quant_lock.snapshot()


@pytest.mark.parametrize("module", quant_lock.MODULES)
def test_public_interface_is_locked(module: str) -> None:
    assert CURRENT["modules"][module] == LOCK["modules"][module]


@pytest.mark.parametrize("table", ["metrics", "factors"])
def test_metric_names_and_factor_params_are_locked(table: str) -> None:
    assert CURRENT[table] == LOCK[table]


def test_lock_covers_every_module() -> None:
    assert set(LOCK["modules"]) == set(quant_lock.MODULES)
    found = {
        info.name
        for info in pkgutil.walk_packages(quant.__path__, prefix="quant.")
        if not info.ispkg
    }
    public = {name for name in found if not name.rsplit(".", 1)[-1].startswith("_")}
    assert public == set(quant_lock.MODULES) - {"quant.rules"}, "内部辅助模块请以下划线开头"


@pytest.mark.parametrize("module_name", quant_lock.MODULES)
def test_everything_public_is_documented(module_name: str) -> None:
    module = importlib.import_module(module_name)
    assert inspect.getdoc(module)
    for name in module.__all__:
        item = getattr(module, name)
        if inspect.isclass(item) or inspect.isfunction(item):
            assert inspect.getdoc(item), f"{module_name}.{name} 缺 docstring"
        assert not inspect.iscoroutinefunction(item), "quant 只有同步纯函数"
