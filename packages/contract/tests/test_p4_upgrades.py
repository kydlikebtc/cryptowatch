"""pivots / macro 在 P4 的升级：1.0 兼容边界、新增字段的约束、P4 可用态夹具防漂移。"""

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from contract import (
    BLOCK_SPECS,
    SUSPECT_MODEL_IDS,
    ComboHit,
    ContentHashMismatchError,
    EnvelopeValidationError,
    MacroBlock,
    MacroEvent,
    MacroItem,
    PivotsBlock,
    SuspectCombos,
    Suspected,
    SuspectFeature,
    SuspectModel,
    content_hash,
    parse_envelope,
)
from contract.samples import (
    P4_VARIANTS,
    build_macro_p4_block,
    build_p4_variants,
    build_pivots_block,
    build_pivots_p4_block,
)

GENERATED_MS = 1_797_674_400_000
SPEC_FIELDS: dict[type[BaseModel], list[str]] = {
    SuspectModel: [
        "id", "label", "kind", "score", "threshold", "fired", "features", "precision_pct", "n",
        "ci_low_pct", "ci_high_pct", "lift", "sample_tag", "in_sample",
    ],
    SuspectFeature: ["id", "label", "hit", "value"],
    SuspectCombos: [
        "active", "total", "rows_total", "rows_done", "reestimated_ms", "next_ms", "active_hits",
    ],
    ComboHit: ["combo_id", "label", "kind"],
    MacroEvent: [
        "id", "kind", "title", "ts_ms", "importance", "tentative", "verified", "verified_ms",
        "source",
    ],
}  # fmt: skip
SUSPECTED_NEW_KEYS = {
    "as_of_ms", "rule_version", "base_rate_all_pct", "base_rate_rows_pct", "fired_high",
    "fired_low", "models", "combos",
}  # fmt: skip
ITEM_NEW_KEYS = {"kv", "note", "attribution", "stale"}


def _drop_context(payload: dict[str, Any]) -> dict[str, Any]:
    """去掉已确认拐点上的 `context`：那是 pivots-1.2 才有的键。"""
    levels = [
        {
            **level,
            "confirmed": [
                {k: v for k, v in point.items() if k != "context"} for point in level["confirmed"]
            ],
        }
        for level in payload["levels"]
    ]
    return {**payload, "levels": levels}


def _dump(model: BaseModel) -> dict[str, Any]:
    data: dict[str, Any] = model.model_dump(mode="json")
    return data


def _legacy(fixtures_dir: Path, block: str) -> dict[str, Any]:
    path = fixtures_dir / "legacy" / f"{block}-1.0.envelope.json"
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


@pytest.mark.parametrize("model", list(SPEC_FIELDS), ids=lambda m: m.__name__)
def test_new_models_lock_their_fields(model: type[BaseModel]) -> None:
    assert list(model.model_fields) == SPEC_FIELDS[model]
    assert all(f.is_required() for f in model.model_fields.values())


def test_pivots_1_0_payload_still_validates(fixtures_dir: Path) -> None:
    raw = _legacy(fixtures_dir, "pivots")
    assert raw["schema_version"] == "pivots-1.0"
    assert set(raw["payload"]["suspected"]) == {"available", "reason"}
    block = PivotsBlock.model_validate(raw["payload"])
    dumped = _drop_context(_dump(block))
    current = _drop_context(_dump(build_pivots_block()))
    assert dumped == current, "除确认时的盘面外，主夹具与 1.0 时期语义相同"
    dumped["suspected"] = {
        k: v for k, v in dumped["suspected"].items() if k not in SUSPECTED_NEW_KEYS
    }
    assert dumped == raw["payload"]
    assert content_hash(dumped) == raw["content_hash"]


def test_macro_1_0_payload_still_validates(fixtures_dir: Path) -> None:
    raw = _legacy(fixtures_dir, "macro")
    assert raw["schema_version"] == "macro-1.0"
    block = MacroBlock.model_validate(raw["payload"])
    assert block.events == ()
    dumped = _dump(block)
    assert dumped.pop("events") == []
    dumped["items"] = [
        {k: v for k, v in item.items() if k not in ITEM_NEW_KEYS} for item in dumped["items"]
    ]
    assert dumped == raw["payload"]
    assert content_hash(dumped) == raw["content_hash"]


@pytest.mark.parametrize("block", P4_VARIANTS)
def test_1_0_envelopes_are_refused_at_the_envelope_layer(block: str, fixtures_dir: Path) -> None:
    """与 ladder-1.1 相同的边界：兼容只到 payload 这一层，中继与计算节点要同批升级。"""
    raw = _legacy(fixtures_dir, block)
    with pytest.raises(EnvelopeValidationError, match="schema_version"):
        parse_envelope(block, raw)
    with pytest.raises(ContentHashMismatchError):
        parse_envelope(block, {**raw, "schema_version": BLOCK_SPECS[block].schema_version})


def test_p4_variant_fixtures_match_generator(fixtures_dir: Path) -> None:
    built = {e.block: e for e in build_p4_variants()}
    assert tuple(built) == P4_VARIANTS == ("pivots", "macro")
    for block, envelope in built.items():
        raw = (fixtures_dir / "p4" / f"{block}.envelope.json").read_bytes()
        assert parse_envelope(block, raw) == envelope, (
            "夹具过期，请运行 uv run python -m contract.samples"
        )


# ---------------------------------------------------------------- 疑似拐点
def test_available_suspected_sample() -> None:
    block = build_pivots_p4_block()
    suspected = block.suspected
    assert PivotsBlock.model_validate(_dump(block)) == block
    assert tuple(m.id for m in suspected.models) == SUSPECT_MODEL_IDS
    assert (suspected.fired_high, suspected.fired_low) == (1, 0)
    assert {m.sample_tag for m in suspected.models} == {"ok", "low_confidence", "insufficient"}
    base = suspected.base_rate_rows_pct
    assert base is not None
    for model in suspected.models:
        if model.precision_pct is not None:
            assert model.lift == pytest.approx(model.precision_pct / base, abs=0.01)
            assert model.ci_low_pct is not None
            assert model.ci_high_pct is not None
            assert model.ci_low_pct < model.precision_pct < model.ci_high_pct
    features = [f for m in suspected.models for f in m.features]
    assert any(f.hit is None and f.value is None for f in features), (
        "不可用的条件写 null 不写 false"
    )


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        ({"models": []}, "models"),
        ({"combos": None}, "combos"),
        ({"as_of_ms": None}, "as_of_ms"),
        ({"fired_low": 1}, "fired_high"),
        ({"available": False}, "available=false"),
    ],
)
def test_suspected_constraints(patch: dict[str, Any], message: str) -> None:
    suspected = _dump(build_pivots_p4_block().suspected)
    with pytest.raises(ValidationError, match=message):
        Suspected.model_validate({**suspected, **patch})


@pytest.mark.parametrize(
    ("index", "patch", "message"),
    [
        (0, {"fired": False}, "fired"),
        (0, {"kind": None}, "fired"),
        (0, {"n": 40}, "sample_tag"),
        (0, {"ci_low_pct": None}, "区间"),
        (2, {"precision_pct": 50.0, "ci_low_pct": 30.0, "ci_high_pct": 70.0}, "样本不足"),
        (0, {"score": 140}, "less than or equal to 100"),
    ],
)
def test_suspect_model_constraints(index: int, patch: dict[str, Any], message: str) -> None:
    model = _dump(build_pivots_p4_block().suspected.models[index])
    with pytest.raises(ValidationError, match=message):
        SuspectModel.model_validate({**model, **patch})


def test_combo_counts_are_bounded() -> None:
    combos = _dump(build_pivots_p4_block().suspected)["combos"]
    for patch in ({"active": 241}, {"rows_done": 813}):
        with pytest.raises(ValidationError, match="active"):
            SuspectCombos.model_validate({**combos, **patch})
    with pytest.raises(ValidationError, match="active_hits"):
        SuspectCombos.model_validate({**combos, "active_hits": combos["active_hits"] * 6})


# ---------------------------------------------------------------- 宏观
def test_connected_macro_sample() -> None:
    block = build_macro_p4_block()
    items = {item.id: item for item in block.items}
    assert MacroBlock.model_validate(_dump(block)) == block
    assert {k for k, v in items.items() if not v.available} == {"etf_flow", "kalshi_fed"}
    assert [k for k, v in items.items() if v.stale] == ["onchain_cdd"]
    assert all(items[k].attribution for k in ("onchain_pnl", "onchain_cdd"))
    hours = (block.events[0].ts_ms - GENERATED_MS) / 3_600_000
    assert (items["econ_calendar"].unit, items["econ_calendar"].value) == ("h", round(hours, 1))
    assert all(0 < e.ts_ms - GENERATED_MS <= 45 * 86_400_000 for e in block.events)
    assert (
        {e.tentative for e in block.events} == {e.verified for e in block.events} == {True, False}
    )


def test_macro_1_1_constraints() -> None:
    block = _dump(build_macro_p4_block())
    missing = next(item for item in block["items"] if not item["available"])
    with pytest.raises(ValidationError, match="stale"):
        MacroItem.model_validate({**missing, "stale": True})
    event = block["events"][0]
    with pytest.raises(ValidationError, match="verified_ms"):
        MacroEvent.model_validate({**event, "verified_ms": None})
    with pytest.raises(ValidationError, match="kind"):
        MacroEvent.model_validate({**event, "kind": "other"})
    with pytest.raises(ValidationError, match="events 的 id 重复"):
        MacroBlock.model_validate({**block, "events": [event, event]})
    with pytest.raises(ValidationError, match="升序"):
        MacroBlock.model_validate({**block, "events": list(reversed(block["events"]))})
    many = [{**event, "id": f"e{i}"} for i in range(13)]
    with pytest.raises(ValidationError, match="events"):
        MacroBlock.model_validate({**block, "events": many})
