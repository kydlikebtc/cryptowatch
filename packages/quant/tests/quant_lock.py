"""生成 `quant` 公开接口的快照，`test_signatures.py` 拿它与 `signatures.lock.json` 逐项比对。

快照内容（按各模块的 `__all__`）：函数签名；dataclass 字段（名字、类型、默认值）与方法；
pydantic 模型的字段名；协议方法；`Literal` 取值；序列清单与因子的 `id → fn / params 键`。

有意改接口时重新生成（在仓库根目录）::

    .venv/bin/python packages/quant/tests/quant_lock.py
"""

from __future__ import annotations

import dataclasses
import importlib
import inspect
import json
import re
from pathlib import Path
from typing import Any, Literal, get_args, get_origin

from pydantic import BaseModel, RootModel

from quant.factors.metrics import METRICS
from quant.factors.spec import load_factor_set

LOCK_PATH = Path(__file__).with_name("signatures.lock.json")
MODULES = (
    "quant.series",
    "quant.asof",
    "quant.rules",
    "quant.norm",
    "quant.labels",
    "quant.outcomes",
    "quant.exchange",
    "quant.evidence",
    "quant.stats.wilson",
    "quant.stats.rank",
    "quant.stats.newey_west",
    "quant.stats.fdr",
    "quant.stats.binom",
    "quant.stats.effn",
    "quant.factors.metrics",
    "quant.factors.params",
    "quant.factors.spec",
    "quant.factors.declare",
    "quant.factors.registry",
    "quant.factors.windows",
    "quant.factors.panel",
    "quant.factors.flow",
    "quant.factors.positioning",
    "quant.factors.options",
    "quant.factors.vol",
    "quant.factors.structure",
    "quant.factors.external",
    "quant.scorer.model",
    "quant.scorer.score",
    "quant.pivots.conditions",
    "quant.pivots.truth",
    "quant.pivots.models",
    "quant.pivots.combos",
)


def _signature(func: Any) -> str:
    """签名文本；默认值是函数时去掉内存地址，否则每次运行都不同。"""
    prefix = "async " if inspect.iscoroutinefunction(func) else ""
    return prefix + re.sub(r" at 0x[0-9a-f]+", "", str(inspect.signature(func)))


def _member(name: str, member: Any) -> str | None:
    if name.startswith("_") and name not in ("__init__", "__call__"):
        return None
    if isinstance(member, property) and member.fget is not None:
        return f"property -> {inspect.signature(member.fget).return_annotation}"
    if isinstance(member, classmethod):
        return "classmethod " + _signature(member.__func__)
    return _signature(member) if inspect.isfunction(member) else None


def _class(cls: type) -> dict[str, Any]:
    members = {name: _member(name, member) for name, member in vars(cls).items()}
    methods = {name: text for name, text in sorted(members.items()) if text is not None}
    if dataclasses.is_dataclass(cls) or getattr(cls, "_is_protocol", False):
        methods.pop("__init__", None)
    out: dict[str, Any] = {"methods": methods} if methods else {}
    if dataclasses.is_dataclass(cls):
        out["fields"] = [
            f"{f.name}: {f.type}"
            + ("" if f.default is dataclasses.MISSING else f" = {f.default!r}")
            for f in dataclasses.fields(cls)
        ]
    elif issubclass(cls, BaseModel) and not issubclass(cls, RootModel):
        out["fields"] = [
            name if info.is_required() else f"{name}?" for name, info in cls.model_fields.items()
        ]
    return out


def describe(module_name: str) -> dict[str, Any]:
    """一个模块的公开接口。"""
    module = importlib.import_module(module_name)
    out: dict[str, Any] = {}
    for name in module.__all__:
        item = getattr(module, name)
        if inspect.isclass(item):
            out[name] = _class(item) if item.__module__ == module_name else "转出"
        elif inspect.isfunction(item):
            out[name] = _signature(item) if item.__module__ == module_name else "转出"
        elif get_origin(item) is Literal:
            out[name] = list(get_args(item))
        else:
            out[name] = "常量"
    return out


def snapshot() -> dict[str, Any]:
    """当前代码的接口快照（可 JSON 序列化）。"""
    factors = load_factor_set().factors
    return {
        "modules": {name: describe(name) for name in MODULES},
        "metrics": {m.name: [m.kind, *m.venues] for m in METRICS},
        "factors": {s.id: [s.fn, *sorted(s.params.keys())] for s in factors},
    }


if __name__ == "__main__":
    text = json.dumps(snapshot(), ensure_ascii=False, indent=2) + "\n"
    LOCK_PATH.write_text(text, encoding="utf-8")
