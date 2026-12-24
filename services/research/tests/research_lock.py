"""生成 `research` 公开接口的快照，`test_signatures.py` 拿它与 `signatures.lock.json` 比对。

描述规则复用 `packages/quant/tests/quant_lock.py`，两边口径一致。有意改接口时重新生成
（在仓库根目录）::

    .venv/bin/python services/research/tests/research_lock.py
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

from research.cli import COMMANDS
from research.storage.models import Base

LOCK_PATH = Path(__file__).with_name("signatures.lock.json")
_HELPER = Path(__file__).resolve().parents[3] / "packages" / "quant" / "tests" / "quant_lock.py"
MODULES = (
    "research.errors",
    "research.config",
    "research.commands",
    "research.cli",
    "research.reader",
    "research.backfill",
    "research.panel",
    "research.transfer",
    "research.evidence",
    "research.scorer_diff",
    "research.collectors.base",
    "research.storage.engine",
    "research.storage.series",
    "research.storage.panels",
    "research.storage.events",
    "research.storage.runs",
    "research.study.splits",
    "research.study.report",
    "research.study.factors",
    "research.study.events",
    "research.study.fit",
    "research.study.evaluate",
    "research.study.pivots",
)


def _helper() -> ModuleType:
    spec = importlib.util.spec_from_file_location("_quant_lock_helper", _HELPER)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"读不到 {_HELPER}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def snapshot() -> dict[str, Any]:
    """当前代码的接口快照（可 JSON 序列化）。"""
    describe = _helper().describe
    return {
        "modules": {name: describe(name) for name in MODULES},
        "commands": {" ".join(c.path): c.handler for c in COMMANDS},
        "tables": {
            table.name: [
                f"{column.name}{'*' if column.primary_key else ''}{'?' if column.nullable else ''}"
                for column in table.columns
            ]
            for table in Base.metadata.sorted_tables
        },
    }


if __name__ == "__main__":
    text = json.dumps(snapshot(), ensure_ascii=False, indent=2) + "\n"
    LOCK_PATH.write_text(text, encoding="utf-8")
