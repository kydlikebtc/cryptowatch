"""P2 地基的签名锁：并行阶段谁也不许改这些签名、字段与注册信息。

`p2_signatures.lock.json` 是地基阶段定稿时生成的快照。实现方只填函数体：
- 这里失败说明有人改了签名 / 字段 / 规则注册信息——改回去，不要改锁文件；
- 确实必须偏离时，在交付报告的 deviations 里写明原因，再由集成方统一更新锁文件
  （`python -c "import json, p2_lock; ..."`，见 `p2_lock.snapshot`）。
"""

from __future__ import annotations

import importlib
import inspect
import json
from pathlib import Path
from typing import Any

import pytest

from market.calc.states import STATE_TYPES
from market.ports import Store
from market.ports_p2 import P2Store
from market.sentinel.registry import default_registry
from market.sentinel.types import RULE_IDS
from market.storage.repo import MarketRepo

from . import p2_lock

LOCK: dict[str, Any] = json.loads(
    (Path(__file__).with_name("p2_signatures.lock.json")).read_text(encoding="utf-8")
)
CURRENT = p2_lock.snapshot()

PURE_MODULES = (
    "market.calc._bars",
    "market.calc._levels",
    "market.calc.range",
    "market.calc.breakout",
    "market.calc.wave",
    "market.calc.pivots",
    "market.calc.divergence",
    "market.calc.traps",
    "market.calc.structure",
    "market.calc.ladder_p2",
    "market.calc.state_codec",
    "market.sentinel.engine",
    "market.sentinel.context",
    "market.sentinel.texts",
)
FORBIDDEN_IMPORTS = ("time", "datetime", "asyncio", "httpx", "sqlalchemy", "random", "os")


@pytest.mark.parametrize("module", sorted(LOCK["functions"]))
def test_function_signatures_are_locked(module: str) -> None:
    assert CURRENT["functions"][module] == LOCK["functions"][module]


@pytest.mark.parametrize("module", sorted(LOCK["types"]))
def test_type_fields_and_methods_are_locked(module: str) -> None:
    assert CURRENT["types"][module] == LOCK["types"][module]


def test_sentinel_rule_registrations_are_locked() -> None:
    assert CURRENT["sentinel_rules"] == LOCK["sentinel_rules"]
    assert set(LOCK["sentinel_rules"]) == set(RULE_IDS)
    assert default_registry().rule_ids == tuple(LOCK["sentinel_rules"])


def test_lock_covers_everything_exported() -> None:
    assert set(CURRENT["functions"]) == set(LOCK["functions"])
    assert set(CURRENT["types"]) == set(LOCK["types"])


@pytest.mark.parametrize("module_name", sorted(LOCK["functions"]))
def test_public_functions_have_docstrings(module_name: str) -> None:
    module = importlib.import_module(module_name)
    for name in LOCK["functions"][module_name]:
        assert inspect.getdoc(getattr(module, name)), f"{module_name}.{name} 缺 docstring"


@pytest.mark.parametrize("module_name", PURE_MODULES)
def test_pure_modules_do_not_import_clock_network_or_db(module_name: str) -> None:
    module = importlib.import_module(module_name)
    source = inspect.getsource(module)
    for name in FORBIDDEN_IMPORTS:
        assert f"import {name}\n" not in source, f"{module_name} 不许 import {name}"
        assert f"from {name} import" not in source, f"{module_name} 不许 import {name}"
    for name in LOCK["functions"][module_name]:
        assert not inspect.iscoroutinefunction(getattr(module, name)), "核心必须是同步纯函数"


def test_state_types_are_frozen_slotted_dataclasses() -> None:
    for cls in STATE_TYPES:
        params = cls.__dataclass_params__  # type: ignore[attr-defined]
        assert params.frozen, cls.__name__
        assert "__slots__" in vars(cls), cls.__name__
        assert "cursor_ms" in {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]


def test_store_inherits_p2_methods_and_repo_implements_them() -> None:
    p2_methods = set(LOCK["types"]["market.ports_p2"]["P2Store"]["methods"])
    assert len(p2_methods) == 17
    assert P2Store in Store.__mro__
    for name in p2_methods:
        port_sig = inspect.signature(getattr(P2Store, name))
        repo_sig = inspect.signature(getattr(MarketRepo, name))
        assert list(repo_sig.parameters) == list(port_sig.parameters), name
        assert repo_sig.return_annotation == port_sig.return_annotation, name
