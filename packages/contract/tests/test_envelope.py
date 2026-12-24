"""contract.envelope：规范 JSON、content_hash、信封构建与解析。"""

import hashlib
import json
from typing import Any

import pytest
from pydantic import ValidationError

from contract import (
    BlockEnvelope,
    ContentHashMismatchError,
    ContractError,
    CoreBlock,
    DataHealth,
    EnvelopeValidationError,
    UnknownBlockError,
    build_envelope,
    canonical_json,
    content_hash,
    dump_envelope,
    parse_core_envelope,
    parse_envelope,
    parse_squeeze_envelope,
    verify_content_hash,
)
from contract.envelope import BLOCK_SPECS
from contract.samples import build_core_envelope, build_squeeze_envelope


def _core() -> CoreBlock:
    return CoreBlock(
        data_health=(
            DataHealth(source="binance.rest", ok=True, last_ok_ms=10, latency_ms=85, error=None),
        ),
        notices=("维护通知",),
    )


def test_canonical_json_sorts_keys_compact_and_keeps_unicode() -> None:
    assert canonical_json({"b": 1, "a": {"币": "测试", "x": [1.5, None, True]}}) == (
        '{"a":{"x":[1.5,null,true],"币":"测试"},"b":1}'
    )


def test_canonical_json_matches_spec_formula_for_models() -> None:
    payload = _core()
    expected = json.dumps(
        payload.model_dump(mode="json", by_alias=True),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    assert canonical_json(payload) == expected


def test_canonical_json_rejects_nan_and_infinity() -> None:
    with pytest.raises(ContractError):
        canonical_json({"x": float("nan")})
    with pytest.raises(ContractError):
        canonical_json({"x": float("inf")})


def test_canonical_json_rejects_non_json_types() -> None:
    with pytest.raises(ContractError):
        canonical_json({"x": {1, 2}})  # type: ignore[dict-item]


def test_content_hash_is_sha256_of_canonical_json() -> None:
    payload = _core()
    expected = hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
    assert content_hash(payload) == expected
    assert content_hash(payload.model_dump(mode="json")) == expected


def test_build_envelope_fills_schema_version_and_hash() -> None:
    payload = _core()
    envelope = build_envelope("core", payload, generated_ms=1_797_674_400_000, cadence_s=600)
    assert envelope.block == "core"
    assert envelope.schema_version == "core-1.0"
    assert envelope.generated_ms == 1_797_674_400_000
    assert envelope.cadence_s == 600
    assert envelope.content_hash == content_hash(payload)
    assert envelope.payload is payload
    assert verify_content_hash(envelope)


def test_block_specs_cover_p0_blocks() -> None:
    assert {"squeeze", "core"} <= set(BLOCK_SPECS)
    assert all(spec.name == name for name, spec in BLOCK_SPECS.items())
    assert BLOCK_SPECS["squeeze"].schema_version == "squeeze-1.2"
    assert BLOCK_SPECS["core"].schema_version == "core-1.0"


def test_build_envelope_rejects_unknown_block_and_wrong_payload_type() -> None:
    with pytest.raises(UnknownBlockError):
        build_envelope("sentinel", _core(), generated_ms=1, cadence_s=600)
    with pytest.raises(ContractError, match="SqueezeBlock"):
        build_envelope("squeeze", _core(), generated_ms=1, cadence_s=600)


def test_envelope_is_frozen_and_validates_fields() -> None:
    envelope = build_envelope("core", _core(), generated_ms=1, cadence_s=600)
    with pytest.raises(ValidationError):
        envelope.cadence_s = 1  # type: ignore[misc]
    with pytest.raises(ValidationError):
        build_envelope("core", _core(), generated_ms=-1, cadence_s=600)
    with pytest.raises(ValidationError):
        build_envelope("core", _core(), generated_ms=1, cadence_s=0)
    with pytest.raises(ValidationError):
        BlockEnvelope[CoreBlock](
            block="core",
            schema_version="core-1.0",
            generated_ms=1,
            cadence_s=600,
            content_hash="not-a-hash",
            payload=_core(),
        )


@pytest.mark.parametrize("as_type", ["bytes", "str", "dict"])
def test_parse_round_trip(as_type: str) -> None:
    envelope = build_squeeze_envelope()
    raw_bytes = dump_envelope(envelope)
    raw: bytes | str | dict[str, Any] = {
        "bytes": raw_bytes,
        "str": raw_bytes.decode("utf-8"),
        "dict": json.loads(raw_bytes),
    }[as_type]
    assert parse_envelope("squeeze", raw) == envelope
    assert parse_squeeze_envelope(raw) == envelope


def test_parse_core_round_trip() -> None:
    envelope = build_core_envelope()
    assert parse_core_envelope(dump_envelope(envelope)) == envelope


def test_dump_envelope_is_canonical_utf8() -> None:
    envelope = build_core_envelope()
    raw = dump_envelope(envelope)
    assert raw == canonical_json(envelope).encode("utf-8")
    assert json.loads(raw)["content_hash"] == envelope.content_hash


def _core_dict() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(dump_envelope(build_core_envelope()))
    return data


def test_parse_rejects_tampered_payload() -> None:
    data = _core_dict()
    data["payload"]["notices"] = [*data["payload"]["notices"], "被篡改"]
    with pytest.raises(ContentHashMismatchError) as excinfo:
        parse_envelope("core", data)
    assert excinfo.value.expected != excinfo.value.actual
    assert excinfo.value.actual == data["content_hash"]


def test_parse_rejects_unknown_block() -> None:
    with pytest.raises(UnknownBlockError):
        parse_envelope("sentinel", _core_dict())


def test_parse_rejects_block_name_mismatch() -> None:
    with pytest.raises(EnvelopeValidationError, match="block"):
        parse_envelope("squeeze", dump_envelope(build_core_envelope()))


def test_parse_rejects_wrong_schema_version() -> None:
    data = _core_dict()
    data["schema_version"] = "core-9.9"
    with pytest.raises(EnvelopeValidationError, match="schema_version"):
        parse_envelope("core", data)


def test_parse_rejects_extra_and_missing_fields() -> None:
    extra = _core_dict()
    extra["payload"]["unexpected"] = 1
    with pytest.raises(EnvelopeValidationError):
        parse_envelope("core", extra)
    missing = _core_dict()
    del missing["cadence_s"]
    with pytest.raises(EnvelopeValidationError):
        parse_envelope("core", missing)


@pytest.mark.parametrize("raw", [b"not json", b"[1,2]", "", b"\xff\xfe"])
def test_parse_rejects_malformed_input(raw: bytes | str) -> None:
    with pytest.raises(EnvelopeValidationError):
        parse_envelope("core", raw)


def test_all_contract_errors_share_base() -> None:
    for error in (UnknownBlockError, EnvelopeValidationError, ContentHashMismatchError):
        assert issubclass(error, ContractError)
