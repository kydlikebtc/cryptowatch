"""生成 P4 接线的签名快照（`test_p4_signatures.py` 拿它与 `p4_signatures.lock.json` 逐项比对）。

内容：`P4Store` 的全部公开方法、任务与采集源的协议、传给它们的 dataclass、五个任务文件的工厂、
运行时入口，以及各表的列与主键。

接线模块（或集成方）更新锁文件，在 `services/market/tests/p4` 目录下执行::

    python -c "import p4_lock; p4_lock.write()"
"""

from __future__ import annotations

import dataclasses
import importlib
import inspect
import json
from pathlib import Path
from typing import Any

from market.p4 import api, hooks, link, store_outcomes, store_panel, wiring
from market.p4.models import P4Base
from market.p4.storage import P4Store

LOCK_PATH = Path(__file__).with_name("p4_signatures.lock.json")
JOB_FILES = ("panel_job", "scorer_job", "suspect_job", "outcomes_job", "macro.build")
FUNCTIONS = (
    ("market.p4.storage", "open_p4_store"),
    ("market.p4.wiring", "build_p4_runtime"),
    ("market.p4.wiring", "connect_p4"),
    ("market.p4.macro.build", "build_sources"),
    *((f"market.p4.{name}", "build_job") for name in JOB_FILES),
)
DATACLASSES = (
    api.CycleCtx, api.JobResult, api.P4Deps, api.P4Outputs, api.SourceDeps,
    store_outcomes.Giveup, store_panel.ScoreRecord, wiring.P4Inputs,
)  # fmt: skip
CLASSES = (P4Store, api.P4Job, api.P4Source, hooks.P4Runtime, link.P4Link)


def _sig(func: Any) -> str:
    prefix = "async " if inspect.iscoroutinefunction(func) else ""
    return prefix + str(inspect.signature(func))


def _methods(cls: type) -> dict[str, str]:
    """公开方法（含继承来的）与构造函数。"""
    found = inspect.getmembers(cls, inspect.isfunction)
    is_protocol = getattr(cls, "_is_protocol", False)
    return {
        name: _sig(member)
        for name, member in found
        if not name.startswith("_") or (name == "__init__" and not is_protocol)
    }


def _attributes(cls: type) -> dict[str, str]:
    return {k: str(v) for k, v in vars(cls).get("__annotations__", {}).items() if k[0] != "_"}


def _fields(cls: Any) -> list[str]:
    return [
        f"{f.name}: {f.type}"
        + ("" if f.default is f.default_factory is dataclasses.MISSING else " = …")
        for f in dataclasses.fields(cls)
    ]


def _tables() -> dict[str, Any]:
    return {
        table.name: {
            "columns": {c.name: f"{c.type}{'' if c.nullable else ' not null'}" for c in table.c},
            "primary_key": [column.name for column in table.primary_key],
        }
        for table in P4Base.metadata.sorted_tables
    }


def snapshot() -> dict[str, Any]:
    """当前代码的签名快照（可 JSON 序列化）。"""
    return {
        "functions": {
            f"{module}.{name}": _sig(getattr(importlib.import_module(module), name))
            for module, name in FUNCTIONS
        },
        "dataclasses": {cls.__name__: _fields(cls) for cls in DATACLASSES},
        "classes": {
            cls.__name__: {"attributes": _attributes(cls), "methods": _methods(cls)}
            for cls in CLASSES
        },
        "job_order": [name for name, _ in wiring.JOB_FACTORIES],
        "patched_blocks": sorted(api.PATCHED_BLOCKS),
        "extra_blocks": sorted(api.EXTRA_BLOCKS),
        "tables": _tables(),
    }


def write() -> None:
    """用当前代码覆盖锁文件。"""
    text = json.dumps(snapshot(), ensure_ascii=False, indent=2, sort_keys=True)
    LOCK_PATH.write_text(text + "\n", encoding="utf-8")
