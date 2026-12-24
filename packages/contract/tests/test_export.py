"""contract.export：JSON Schema 导出与防漂移。"""

import json
from pathlib import Path
from typing import Any

import pytest

from contract import SqueezeCandidate
from contract.export import build_schemas, export_schemas, main

BLOCKS = (
    "squeeze", "core", "market", "derivatives", "structure", "options", "ladder", "macro",
    "range", "pivots", "sentinels",
    "hl_positions", "cex_positions", "liq_est", "panorama", "chain_ladder", "chain_sentinels",
    "score", "sentinel_stats", "chain_sentinel_stats",
)  # fmt: skip
ENVELOPE_FILES = {f"{block}.envelope.schema.json" for block in BLOCKS}
EXPECTED_FILES = ENVELOPE_FILES | {"price.tick.schema.json"}


def _load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def test_build_schemas_returns_one_schema_per_block() -> None:
    schemas = build_schemas()
    assert set(schemas) == EXPECTED_FILES
    for name, schema in schemas.items():
        assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        if name not in ENVELOPE_FILES:
            continue
        assert set(schema["properties"]) == {
            "block", "schema_version", "generated_ms", "cadence_s", "content_hash", "payload",
        }  # fmt: skip
        assert schema["additionalProperties"] is False


def test_candidate_schema_properties_match_model_fields() -> None:
    schema = build_schemas()["squeeze.envelope.schema.json"]
    candidate = schema["$defs"]["SqueezeCandidate"]
    assert set(candidate["properties"]) == set(SqueezeCandidate.model_fields)
    assert set(candidate["required"]) == set(SqueezeCandidate.model_fields)
    assert set(schema["$defs"]["SignalOutcomes"]["properties"]) == {"4h", "24h", "48h", "72h"}


def test_export_writes_files(tmp_path: Path) -> None:
    written = export_schemas(tmp_path / "nested" / "schema")
    assert {p.name for p in written} == EXPECTED_FILES
    for path in written:
        assert path.read_text(encoding="utf-8").endswith("\n")
        assert _load(path) == build_schemas()[path.name]


def test_committed_schema_is_up_to_date(schema_dir: Path) -> None:
    for name, schema in build_schemas().items():
        assert _load(schema_dir / name) == schema, (
            f"{name} 已过期，请运行 uv run python -m contract.export"
        )


def test_main_with_out_dir(tmp_path: Path) -> None:
    assert main(["--out", str(tmp_path)]) == 0
    assert {p.name for p in tmp_path.iterdir()} == EXPECTED_FILES


def test_main_reports_failure_when_target_is_a_file(tmp_path: Path) -> None:
    blocker = tmp_path / "schema"
    blocker.write_text("x", encoding="utf-8")
    assert main(["--out", str(blocker)]) == 1


def test_export_error_propagates(tmp_path: Path) -> None:
    blocker = tmp_path / "schema"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(OSError, match="schema"):
        export_schemas(blocker)


def test_price_tick_schema() -> None:
    schema = build_schemas()["price.tick.schema.json"]
    assert set(schema["properties"]) == set(schema["required"]) == {"symbol", "price", "ts_ms"}
    assert schema["additionalProperties"] is False


def test_terminal_schema_defs_keep_every_key_required() -> None:
    """P1 约定「键必填、缺数据为 null」：每个子模型的 required 必须等于 properties。"""
    for block in BLOCKS[2:]:
        schema = build_schemas()[f"{block}.envelope.schema.json"]
        for def_name, definition in schema["$defs"].items():
            if "properties" in definition:
                assert set(definition["required"]) == set(definition["properties"]), def_name
