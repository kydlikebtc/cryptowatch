"""文件交换清单：模型校验、校验和、数据指纹、读写（逐行编解码见 test_exchange_codec）。"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest
from pydantic import ValidationError

from quant.exchange import (
    EXCHANGE_FORMAT,
    ExchangeError,
    Manifest,
    SeriesFile,
    data_hash,
    dump_manifest,
    lines_checksum,
    parse_manifest,
)

BARS: dict[str, Any] = {
    "kind": "bars", "file": "bars.binance.perp.1h.jsonl", "venue": "binance", "market": "perp",
    "tf": "1h", "metric": None, "rows": 2, "first_ms": 0, "last_ms": 3_600_000, "checksum": "ab",
}  # fmt: skip
POINTS: dict[str, Any] = {
    **BARS, "kind": "points", "file": "points.dvol.jsonl", "venue": None, "market": None,
    "tf": None, "metric": "dvol",
}  # fmt: skip


def test_manifest_round_trips() -> None:
    manifest = Manifest.model_validate(
        {
            "format": EXCHANGE_FORMAT, "symbol": "BTC", "from_ms": 0, "to_ms": 1, "data_hash": "h",
            "created_ms": 1, "series": [BARS, POINTS],
        }
    )  # fmt: skip
    assert Manifest.model_validate_json(manifest.model_dump_json()) == manifest


@pytest.mark.parametrize(
    "bad",
    [
        {**BARS, "tf": None},
        {**BARS, "metric": "dvol"},
        {**POINTS, "venue": "binance"},
        {**POINTS, "metric": None},
        {**BARS, "rows": 0},
        {**BARS, "first_ms": None},
        {**BARS, "file": "../etc/passwd.jsonl"},
    ],
)
def test_ambiguous_or_unsafe_entries_are_rejected(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        SeriesFile.model_validate(bad)


def _file(base: dict[str, Any], **changes: Any) -> SeriesFile:
    return SeriesFile.model_validate({**base, **changes})


def _manifest(*files: SeriesFile, **changes: Any) -> Manifest:
    fields = {
        "format": EXCHANGE_FORMAT, "symbol": "BTC", "from_ms": 0, "to_ms": 1, "created_ms": 1,
        "data_hash": data_hash(files), "series": files, **changes,
    }  # fmt: skip
    return Manifest.model_validate(fields)


def test_checksum_joins_lines_with_newlines_and_streams() -> None:
    expected = hashlib.sha256("a\n中文\nb".encode()).hexdigest()
    assert lines_checksum(["a", "中文", "b"]) == expected
    assert lines_checksum(line for line in ("a", "中文", "b")) == expected
    assert lines_checksum([]) == hashlib.sha256(b"").hexdigest()


def test_checksum_tells_line_boundaries_apart() -> None:
    assert lines_checksum(["ab", "c"]) != lines_checksum(["a", "bc"])
    assert lines_checksum(["a", "b"]) != lines_checksum(["b", "a"])


def test_data_hash_ignores_order_and_file_names() -> None:
    bars, points = _file(BARS), _file(POINTS)
    renamed = _file(BARS, file="other.jsonl")
    assert data_hash([bars, points]) == data_hash([points, renamed])


@pytest.mark.parametrize(
    "changes",
    [{"checksum": "cd"}, {"rows": 3}, {"last_ms": 7_200_000}, {"venue": "okx"}, {"tf": "15m"}],
)
def test_data_hash_changes_with_content(changes: dict[str, Any]) -> None:
    assert data_hash([_file(BARS)]) != data_hash([_file(BARS, **changes)])


def test_manifest_text_round_trips() -> None:
    manifest = _manifest(_file(BARS), _file(POINTS))
    text = dump_manifest(manifest)
    assert text.endswith("}\n")
    assert "\n  " in text
    assert parse_manifest(text) == manifest


@pytest.mark.parametrize(
    "changes",
    [
        {"format": "p4-exchange-2"}, {"data_hash": "tampered"}, {"extra": 1}, {"from_ms": -1},
        {"from_ms": "0"}, {"series": [{**BARS, "rows": 9}]}, {"series": [BARS, BARS]},
    ],
)  # fmt: skip
def test_unusable_manifests_are_rejected(changes: dict[str, Any]) -> None:
    payload = json.loads(dump_manifest(_manifest(_file(BARS))))
    with pytest.raises(ExchangeError):
        parse_manifest(json.dumps({**payload, **changes}))


@pytest.mark.parametrize("text", ["", "[]", "{", "null"])
def test_non_object_manifest_is_rejected(text: str) -> None:
    with pytest.raises(ExchangeError):
        parse_manifest(text)


def test_duplicate_series_are_rejected_even_with_matching_hash() -> None:
    """同一条序列列两次：读取方会不知道该信哪份。"""
    twice = _manifest(_file(BARS), _file(BARS, file="again.jsonl"))
    with pytest.raises(ExchangeError, match="重复"):
        parse_manifest(dump_manifest(twice))


def test_shared_file_name_is_rejected() -> None:
    clash = _manifest(_file(BARS), _file(POINTS, file=BARS["file"]))
    with pytest.raises(ExchangeError, match="重复"):
        parse_manifest(dump_manifest(clash))


@pytest.mark.parametrize(("to_ms", "past"), [(100, False), (101, True)])
def test_manifest_marks_a_range_past_the_dev_end(to_ms: int, past: bool) -> None:
    """导出日期越过开发区终点时，清单里有明确标记；标记与区间对不上的文件拒收。"""
    marked = _manifest(_file(BARS), to_ms=to_ms, dev_end_ms=100, past_dev_end=past)
    assert parse_manifest(dump_manifest(marked)).past_dev_end is past
    payload = json.loads(dump_manifest(marked))
    with pytest.raises(ExchangeError, match="past_dev_end"):
        parse_manifest(json.dumps({**payload, "past_dev_end": not past}))
    with pytest.raises(ExchangeError, match="要么都有"):
        parse_manifest(json.dumps({**payload, "past_dev_end": None}))
    old = {k: v for k, v in payload.items() if k not in ("dev_end_ms", "past_dev_end")}
    assert parse_manifest(json.dumps(old)).dev_end_ms is None
