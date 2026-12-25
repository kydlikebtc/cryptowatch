"""P3 地基的签名锁：并行阶段谁也不许改这些签名、字段与规则键。

这里失败说明有人改了定稿的接口——改回去，不要改锁文件；确实必须偏离时，在交付报告的 deviations
里写明原因，再由集成方统一重新生成（见 `p3_lock` 的说明）。
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import inspect
import json
from pathlib import Path
from typing import Any

import pytest

import chain

from . import p3_lock

LOCK: dict[str, Any] = json.loads(p3_lock.LOCK_FILE.read_text(encoding="utf-8"))
CURRENT = p3_lock.snapshot()
SRC = Path(inspect.getfile(chain)).parent

# 纯函数区：不许碰时钟、网络、数据库、随机数。
FORBIDDEN_STDLIB = {"time", "datetime", "asyncio", "random", "os", "socket", "sqlite3", "threading"}
FORBIDDEN_THIRD = {"httpx", "sqlalchemy", "websockets", "pydantic_settings", "netkit"}
FORBIDDEN_CHAIN = (
    "chain.ports",
    "chain.config",
    "chain.collectors",
    "chain.storage",
    "chain.marketdb",
    "chain.runtime",
    "chain.universe",
    "chain.profile",
)
SEEDED_RANDOM = {"calc/liq_est/calibrate.py"}
"""规格允许用固定种子的随机对照组，只有这一个文件。"""


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def _rel(path: Path) -> str:
    return path.relative_to(SRC).as_posix()


PURE_FILES = sorted(
    [
        *(SRC / "calc").rglob("*.py"),
        SRC / "universe/plan.py",
        *(SRC / "profile" / name for name in ("rounds.py", "walk.py", "folding.py")),
    ]
)
PURE_NEIGHBOURS = {
    "universe/plan.py": {"chain.universe.types"},
    "profile/rounds.py": {"chain.profile.walk", "chain.profile.folding"},
    "profile/folding.py": {"chain.profile.walk"},
}
"""纯函数文件可以用同一个包里的哪些模块：它们自己也是纯的。"""
ALL_FILES = sorted(SRC.rglob("*.py"))


@pytest.mark.parametrize("module", p3_lock.STRICT_MODULES)
def test_strict_modules_are_unchanged(module: str) -> None:
    assert CURRENT["strict"][module] == LOCK["strict"][module]


@pytest.mark.parametrize("module", p3_lock.OPEN_MODULES)
def test_open_modules_keep_everything_that_was_locked(module: str) -> None:
    current = CURRENT["open"][module]
    for name, locked in LOCK["open"][module].items():
        assert name in current, f"{module}.{name} 被删掉或改名了"
        if not isinstance(locked, dict):
            assert current[name] == locked, f"{module}.{name}"
            continue
        for part, expected in locked.items():
            actual = current[name][part]
            if isinstance(expected, list):
                assert [f for f in actual if f in expected] == expected, f"{module}.{name}.{part}"
            else:
                assert expected.items() <= actual.items(), f"{module}.{name}.{part}"


def test_lock_covers_every_module_and_facade() -> None:
    assert set(LOCK["strict"]) == set(p3_lock.STRICT_MODULES)
    assert set(LOCK["open"]) == set(p3_lock.OPEN_MODULES)
    for name, exported in LOCK["facades"].items():
        missing = set(exported) - set(CURRENT["facades"][name])
        assert not missing, f"{name} 少导出了 {sorted(missing)}"


def test_environment_variables_are_unchanged() -> None:
    assert CURRENT["settings"] == LOCK["settings"]


@pytest.mark.parametrize("module_name", [*p3_lock.STRICT_MODULES, *p3_lock.OPEN_MODULES])
def test_public_items_have_docstrings(module_name: str) -> None:
    module = importlib.import_module(module_name)
    for name in module.__all__:
        obj = getattr(module, name)
        if inspect.isfunction(obj) or (inspect.isclass(obj) and obj.__module__ == module_name):
            assert inspect.getdoc(obj), f"{module_name}.{name} 缺 docstring"


@pytest.mark.parametrize("module_name", [*p3_lock.STRICT_MODULES, *p3_lock.OPEN_MODULES])
def test_dataclasses_are_frozen_with_slots(module_name: str) -> None:
    module = importlib.import_module(module_name)
    for name in module.__all__:
        obj = getattr(module, name)
        if inspect.isclass(obj) and dataclasses.is_dataclass(obj):
            params = vars(obj)["__dataclass_params__"]
            assert params.frozen, f"{module_name}.{name} 必须 frozen"
            assert "__slots__" in vars(obj), f"{module_name}.{name} 必须 slots"


@pytest.mark.parametrize("path", PURE_FILES, ids=_rel)
def test_pure_code_does_not_touch_clock_network_or_db(path: Path) -> None:
    imports = _imports(path)
    roots = {name.split(".")[0] for name in imports}
    allowed = {"random"} if _rel(path) in SEEDED_RANDOM else set()
    assert not roots & (FORBIDDEN_STDLIB | FORBIDDEN_THIRD) - allowed
    crossing = {n for n in imports if n.startswith(FORBIDDEN_CHAIN)}
    assert not crossing - PURE_NEIGHBOURS.get(_rel(path), set())


SHARED_CALC = {"chain.calc.mathx", "chain.calc.levels"}
"""各计算器共用的纯函数，只收发数字，不是哪个计算器的内部类型。"""


QUANT_USERS = {
    "ports_outcomes.py",
    "rules/outcomes.py",
    "runtime/outcome_bars.py",
    "runtime/outcome_baseline.py",
    "runtime/outcomes_part.py",
    "runtime/wiring.py",
    "storage/outcomes.py",
    "testing/_memory_outcomes.py",
}
"""用到 `quant` 的文件（P5 规格第 3 节：事后表现复用它的纯函数）；它是公共包，不是别的服务。"""


@pytest.mark.parametrize("path", ALL_FILES, ids=_rel)
def test_service_boundaries(path: Path) -> None:
    imports = _imports(path)
    roots = {name.split(".")[0] for name in imports}
    assert not roots & {"market", "squeeze", "relay", "research"}, "服务之间互不 import"
    if "quant" in roots:
        assert _rel(path) in QUANT_USERS, "量化公共包只用来算哨兵的事后表现"
    if not _rel(path).startswith("testing/"):
        assert not any(name.startswith("chain.testing") for name in imports)
    if _rel(path).startswith("sentinel/") or _rel(path) == "calc/ladder.py":
        internal = {n for n in imports if n.startswith("chain.calc.")} - SHARED_CALC
        assert not internal, "哨兵与梯度条目只依赖契约，不依赖各计算器的内部类型"


@pytest.mark.parametrize("path", ALL_FILES, ids=_rel)
def test_files_stay_small(path: Path) -> None:
    assert len(path.read_text(encoding="utf-8").splitlines()) < 400
