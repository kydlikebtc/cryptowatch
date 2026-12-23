"""导出 JSON Schema：`uv run python -m contract.export [--out DIR]`。

每个块导出一个信封级 schema（`<block>.envelope.schema.json`），payload 的全部子模型在 `$defs` 里；
实时价不走信封，单独导出 `price.tick.schema.json`。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

from common.logging import configure, get_logger
from contract.envelope import BLOCK_SPECS
from contract.price import PriceTick

_log = get_logger(__name__)

JSON_SCHEMA_DIALECT: Final = "https://json-schema.org/draft/2020-12/schema"
PRICE_TICK_SCHEMA_FILE: Final = "price.tick.schema.json"
PRICE_TICK_SCHEMA_VERSION: Final = "price-1.0"
DEFAULT_SCHEMA_DIR: Final = Path(__file__).resolve().parents[2] / "schema"


def build_schemas() -> dict[str, dict[str, Any]]:
    """生成全部 schema：文件名 → JSON Schema（序列化视角，键用线上别名）。"""
    schemas: dict[str, dict[str, Any]] = {}
    for spec in BLOCK_SPECS.values():
        schema = spec.envelope_type.model_json_schema(mode="serialization", by_alias=True)
        schemas[f"{spec.name}.envelope.schema.json"] = {
            "$schema": JSON_SCHEMA_DIALECT,
            "$id": f"{spec.schema_version}/envelope",
            **schema,
            "title": f"{spec.name} 块信封（{spec.schema_version}）",
        }
    schemas[PRICE_TICK_SCHEMA_FILE] = {
        "$schema": JSON_SCHEMA_DIALECT,
        "$id": f"{PRICE_TICK_SCHEMA_VERSION}/tick",
        **PriceTick.model_json_schema(mode="serialization", by_alias=True),
        "title": f"实时价（{PRICE_TICK_SCHEMA_VERSION}）",
    }
    return schemas


def export_schemas(out_dir: Path) -> list[Path]:
    """把 schema 写进 `out_dir`（不存在则创建），返回写出的文件路径。

    Raises:
        OSError: 目录无法创建或文件无法写入。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name, schema in build_schemas().items():
        path = out_dir / name
        text = json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True)
        path.write_text(text + "\n", encoding="utf-8")
        _log.info("schema_exported", path=str(path), bytes=len(text) + 1)
        written.append(path)
    return written


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口；成功返回 0，写盘失败返回 1。"""
    parser = argparse.ArgumentParser(description="导出契约的 JSON Schema")
    parser.add_argument("--out", type=Path, default=DEFAULT_SCHEMA_DIR, help="输出目录")
    args = parser.parse_args(argv)
    configure("contract")
    try:
        written = export_schemas(args.out)
    except OSError as exc:
        _log.error("schema_export_failed", out_dir=str(args.out), error=str(exc))
        return 1
    _log.info("schema_export_done", out_dir=str(args.out), files=len(written))
    return 0


if __name__ == "__main__":
    sys.exit(main())
