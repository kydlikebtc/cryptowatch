"""生成 P3 地基的签名快照（`test_p3_signatures.py` 拿它与 `p3_signatures.lock.json` 比对）。

- `strict`：领域类型、端口、配置、规则模型、哨兵快照、共用工具——一个字段都不许增删改。
- `open`：各模块的公开函数与类型——锁住的必须原样都在，可以另加新的；状态类可以加字段。

重新生成（只有集成方在 deviations 里批准之后才做）：
`python -m services.chain.tests.foundation.p3_lock`（在仓库根执行）。
"""

from __future__ import annotations

import dataclasses
import importlib
import inspect
import json
from pathlib import Path
from typing import Any, Final, get_args

from pydantic import BaseModel

from chain.config import Settings

LOCK_FILE: Final = Path(__file__).with_name("p3_signatures.lock.json")

STRICT_MODULES: Final = (
    "chain.domain_hl",
    "chain.domain_hl_rows",
    "chain.domain_cex",
    "chain.domain_store",
    "chain.ports",
    "chain.ports_store",
    "chain.errors",
    "chain.rules.hl_universe",
    "chain.rules.hl_calc",
    "chain.rules.profiles",
    "chain.rules.cex",
    "chain.rules.liq_est",
    "chain.rules.panorama",
    "chain.rules.ladder",
    "chain.rules.bundle",
    "chain.sentinel.snapshot",
    "chain.calc.state_codec",
    "chain.calc.mathx",
)
OPEN_MODULES: Final = (
    "chain.calc.hl.block",
    "chain.calc.hl.cost_bands",
    "chain.calc.hl.coverage",
    "chain.calc.hl.liq_map",
    "chain.calc.hl.liquidation",
    "chain.calc.hl.moves",
    "chain.calc.hl.positions",
    "chain.calc.hl.quadrants",
    "chain.calc.hl.types",
    "chain.calc.cex.batches",
    "chain.calc.cex.block",
    "chain.calc.cex.hours",
    "chain.calc.cex.tilt",
    "chain.calc.cex.types",
    "chain.calc.liq_est.block",
    "chain.calc.liq_est.buckets",
    "chain.calc.liq_est.calibrate",
    "chain.calc.liq_est.model",
    "chain.calc.liq_est.types",
    "chain.calc.panorama.block",
    "chain.calc.panorama.types",
    "chain.calc.ladder",
    "chain.universe.budget",
    "chain.universe.discovery",
    "chain.universe.plan",
    "chain.universe.runner",
    "chain.universe.types",
    "chain.profile.rounds",
    "chain.profile.service",
    "chain.collectors.hl",
    "chain.collectors.cex",
    "chain.storage",
    "chain.marketdb",
    "chain.sentinel.registry",
)
FACADES: Final = (
    "chain.domain",
    "chain.rules",
    "chain.calc.hl",
    "chain.calc.cex",
    "chain.calc.liq_est",
    "chain.calc.panorama",
    "chain.universe",
    "chain.profile",
    "chain.sentinel",
    "chain.testing",
)


def _sig(func: Any) -> str:
    prefix = "async " if inspect.iscoroutinefunction(func) else ""
    return prefix + str(inspect.signature(func))


def _methods(cls: type) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, member in vars(cls).items():
        is_init = name == "__init__" and not getattr(cls, "_is_protocol", False)
        if name.startswith("_") and not is_init:
            continue
        if isinstance(member, property) and member.fget is not None:
            out[name] = f"property -> {inspect.signature(member.fget).return_annotation}"
        elif inspect.isfunction(member):
            out[name] = _sig(member)
    return out


def _class(cls: type) -> dict[str, Any]:
    if dataclasses.is_dataclass(cls):
        fields = [
            f"{f.name}: {f.type}"
            + ("" if f.default is dataclasses.MISSING else f" = {f.default!r}")
            for f in dataclasses.fields(cls)
        ]
        return {"fields": fields, "methods": _public(cls)}
    if issubclass(cls, BaseModel):
        return {"fields": list(cls.model_fields), "methods": _public(cls)}
    if issubclass(cls, Exception):
        return {"base": cls.__mro__[1].__name__}
    return {"methods": _methods(cls)}


def _public(cls: type) -> dict[str, str]:
    return {name: sig for name, sig in _methods(cls).items() if name != "__init__"}


def _module(name: str) -> dict[str, Any]:
    module = importlib.import_module(name)
    out: dict[str, Any] = {}
    for item in module.__all__:
        obj = getattr(module, item)
        if inspect.isfunction(obj):
            out[item] = _sig(obj)
        elif inspect.isclass(obj):
            if obj.__module__ == name:
                out[item] = _class(obj)
        elif args := get_args(obj):
            out[item] = [str(arg) for arg in args]
    return out


def snapshot() -> dict[str, Any]:
    """当前代码的签名快照（可 JSON 序列化）。"""
    return {
        "strict": {name: _module(name) for name in STRICT_MODULES},
        "open": {name: _module(name) for name in OPEN_MODULES},
        "facades": {name: sorted(importlib.import_module(name).__all__) for name in FACADES},
        "settings": {
            name: str(info.validation_alias) for name, info in Settings.model_fields.items()
        },
    }


def main() -> None:
    """重写锁文件。"""
    text = json.dumps(snapshot(), ensure_ascii=False, indent=1, sort_keys=True)
    LOCK_FILE.write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
