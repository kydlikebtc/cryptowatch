"""因子函数的登记与查找；族模块、规则文件与隔离约定。"""

from __future__ import annotations

import ast
import importlib
import inspect
import re
from pathlib import Path

import pytest

import quant
from quant.asof import AsOf
from quant.factors.declare import declared, factor
from quant.factors.params import Params
from quant.factors.registry import FAMILY_MODULES, lookup, unready
from quant.factors.spec import FactorSet, RawResult, load_factor_set, load_factor_set_version

ROOT = Path(quant.__file__).parent
FORBIDDEN = {"time", "datetime", "random", "os", "asyncio", "httpx", "sqlalchemy", "socket"}
FOREIGN = {"contract", "market", "relay", "squeeze", "chain", "research", "netkit", "publish"}


@pytest.fixture(scope="module")
def factors() -> FactorSet:
    """第 2 版是第 1 版的超集，函数与参数按它核对。"""
    newest = load_factor_set_version("factors-v2")
    assert set(load_factor_set().ids) <= set(newest.ids)
    return newest


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def test_every_rule_points_at_a_function_in_its_own_family_module(factors: FactorSet) -> None:
    table = declared()
    for spec in factors.factors:
        assert spec.fn in table, f"{spec.id} 的函数 {spec.fn} 没有登记"
        assert table[spec.fn].module == FAMILY_MODULES[spec.family], spec.id
    used = {spec.fn for spec in factors.factors}
    ours = {n for n, d in table.items() if d.module in FAMILY_MODULES.values()}
    assert ours == used, "登记了没人用的函数，或规则文件漏了"


def test_docstrings_name_their_factors_and_params(factors: FactorSet) -> None:
    """docstring 是给实现者看的契约：必须点名因子，并列出规则文件给它的每个参数。"""
    shared = {"basis_change": "basis_z", "funding_weighted_change": "funding_weighted"}
    table = declared()
    for spec in factors.factors:
        doc = inspect.getdoc(table[spec.fn].fn) or ""
        assert f"`{spec.id}`" in doc, f"{spec.fn} 的 docstring 没提到 {spec.id}"
        if spec.fn in shared:
            doc += inspect.getdoc(table[shared[spec.fn]].fn) or ""
        listed = set(re.findall(r"`([a-z_0-9]+)`", doc))
        assert spec.params.keys() <= listed, f"{spec.fn}: {spec.params.keys() - listed}"


def test_unimplemented_functions_look_unregistered(factors: FactorSet) -> None:
    pending = {n for n, d in declared().items() if not d.ready}
    assert all(lookup(name) is None for name in pending)
    assert lookup("没有这个函数") is None
    assert set(unready(factors)) == {s.id for s in factors.factors if s.fn in pending}


def test_decorator_registers_once_and_rejects_name_clashes() -> None:
    name = "_test_only_fn"

    @factor(name)
    def first(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
        return RawResult.missing("no_data")

    assert lookup(name) is first
    assert factor(name)(first) is first
    with pytest.raises(ValueError, match="重名"):

        @factor(name)
        def second(reader: AsOf, t_ms: int, params: Params, /) -> RawResult:
            return RawResult.missing("no_data")


def test_quant_touches_no_clock_network_database_or_service() -> None:
    for path in ROOT.rglob("*.py"):
        tops = {name.split(".")[0] for name in _imports(path)}
        assert not tops & (FORBIDDEN | FOREIGN), path


def test_factors_never_import_labels_directly_or_indirectly() -> None:
    """标签含未来信息：从 `quant.factors` 出发的整个导入闭包里都不许出现它们。"""
    pending = [p.stem for p in (ROOT / "factors").glob("*.py")]
    queue = [f"quant.factors.{name}" for name in pending if name != "__init__"]
    seen: set[str] = set()
    while queue:
        module = queue.pop()
        if module in seen or not module.startswith("quant"):
            continue
        seen.add(module)
        source = inspect.getsourcefile(importlib.import_module(module))
        assert source is not None
        for name in _imports(Path(source)):
            parent = ROOT.parent / Path(*name.split("."))
            if parent.with_suffix(".py").exists() or (parent / "__init__.py").exists():
                queue.append(name)
    assert "quant.asof" in seen
    assert not {m for m in seen if m.startswith(("quant.labels", "quant.outcomes"))}
