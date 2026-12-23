"""生成 P2 地基的签名快照（`test_p2_signatures.py` 拿它与 `p2_signatures.lock.json` 逐项比对）。

快照内容：计算器 / 引擎 / 分发器各公开函数的签名，状态与上下文 dataclass 的字段（名字、类型、
默认值），协议的方法签名，规则模型的字段，哨兵规则的注册信息。
"""

from __future__ import annotations

import dataclasses
import importlib
import inspect
from typing import Any

from pydantic import BaseModel

FUNCTION_MODULES = (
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
    "market.sentinel.registry",
    "market.notify.dispatcher",
    "market.rules.p2",
)
TYPE_MODULES = (
    "market.domain_p2",
    "market.calc.states",
    "market.calc.types_p2",
    "market.calc.structure",
    "market.calc._levels",
    "market.calc.ladder_p2",
    "market.sentinel.types",
    "market.sentinel.registry",
    "market.notify.types",
    "market.notify.dispatcher",
    "market.ports_p2",
    "market.rules.structure_model",
)
RULE_MODULES = ("structure", "market", "derivatives", "positioning", "options", "system")


def _sig(func: Any) -> str:
    prefix = "async " if inspect.iscoroutinefunction(func) else ""
    return prefix + str(inspect.signature(func))


def _dataclass(cls: type) -> list[str]:
    out = []
    for f in dataclasses.fields(cls):
        default = "" if f.default is dataclasses.MISSING else f" = {f.default!r}"
        out.append(f"{f.name}: {f.type}{default}")
    return out


def _model(cls: type[BaseModel]) -> list[str]:
    """字段名；带默认值的后面加 `?`（类型的 repr 随 pydantic 版本变，不进快照）。"""
    return [name if info.is_required() else f"{name}?" for name, info in cls.model_fields.items()]


def _methods(cls: type) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, member in vars(cls).items():
        if name.startswith("_") and name != "__init__":
            continue
        if name == "__init__" and getattr(cls, "_is_protocol", False):
            continue
        if isinstance(member, property):
            out[name] = f"property -> {inspect.signature(member.fget).return_annotation}"  # type: ignore[arg-type]
        elif inspect.isfunction(member):
            out[name] = _sig(member)
    return out


def _types(module: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name in module.__all__:
        obj = getattr(module, name)
        if not inspect.isclass(obj) or obj.__module__ != module.__name__:
            continue
        if dataclasses.is_dataclass(obj):
            methods = {k: v for k, v in _methods(obj).items() if k != "__init__"}
            out[name] = {"fields": _dataclass(obj), "methods": methods}
        elif issubclass(obj, BaseModel):
            out[name] = {"fields": _model(obj)}
        else:
            out[name] = {"methods": _methods(obj)}
    return out


def _rules() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name in RULE_MODULES:
        module = importlib.import_module(f"market.sentinel.rules.{name}")
        for spec in module.RULES:
            out[spec.rule_id] = {
                "module": name,
                "cat": spec.cat,
                "needs": sorted(spec.needs),
                "params": sorted(spec.params),
                "function": spec.evaluate.__name__,
                "signature": _sig(spec.evaluate),
            }
    return out


def snapshot() -> dict[str, Any]:
    """当前代码的签名快照（可 JSON 序列化，键有序）。"""
    functions: dict[str, Any] = {}
    for name in FUNCTION_MODULES:
        module = importlib.import_module(name)
        functions[name] = {
            item: _sig(getattr(module, item))
            for item in module.__all__
            if inspect.isfunction(getattr(module, item))
        }
    types = {name: _types(importlib.import_module(name)) for name in TYPE_MODULES}
    build_ladder = importlib.import_module("market.calc.ladder").build_ladder_block
    functions["market.calc.ladder"] = {"build_ladder_block": _sig(build_ladder)}
    return {"functions": functions, "types": types, "sentinel_rules": _rules()}
