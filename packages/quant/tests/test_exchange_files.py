"""长回放汇总与面板旁挂说明：读写往返、版本与内容校验。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from quant.exchange import (
    EVENTS_FILE,
    EXCHANGE_FORMAT,
    METRICS_FILE,
    PIVOTS_FILE,
    ExchangeError,
    PanelFileMeta,
    ProductFile,
    ReplaySummary,
    RuleGap,
    dump_note,
    lines_checksum,
    panel_meta_name,
    parse_panel_meta,
    parse_summary,
)
from quant.series import HOUR_MS

EMPTY = ProductFile(rows=0, checksum=lines_checksum([]))
SUMMARY = ReplaySummary(
    format=EXCHANGE_FORMAT, symbol="BTC", data_hash="abc", from_ms=0, to_ms=HOUR_MS, step_min=15,
    steps=5, rule_versions={"structure": "structure-rules-v1", "sentinels": "s1"},
    skipped_rules=(RuleGap(rule_id="liq_burst", reason="没有强平历史"),),
    partly_skipped_rules=(), limits=("箱内分布为 null",), events={"price_spike": 2},
    pivots={"small": 1}, metrics={"p2.wave.phase": 1},
    files={EVENTS_FILE: EMPTY, METRICS_FILE: EMPTY, PIVOTS_FILE: EMPTY},
)  # fmt: skip
META = PanelFileMeta(
    format=EXCHANGE_FORMAT, rows=2, checksum="cd", first_ms=0, last_ms=HOUR_MS, created_ms=9
)


def test_summary_round_trips_as_readable_json() -> None:
    text = dump_note(SUMMARY)
    assert text.endswith("}\n")
    assert "没有强平历史" in text, "中文不转义，方便直接看"
    assert parse_summary(text) == SUMMARY


def test_panel_meta_round_trips() -> None:
    assert parse_panel_meta(dump_note(META)) == META
    assert panel_meta_name("panel.jsonl") == "panel.jsonl.meta.json"


@pytest.mark.parametrize(
    "changes",
    [
        {"format": "p4-exchange-2"}, {"extra": 1}, {"steps": "5"}, {"to_ms": -1}, {"step_min": 0},
        {"from_ms": 2 * HOUR_MS},
        {"files": {EVENTS_FILE: EMPTY.model_dump()}},
        {"files": {**SUMMARY.model_dump()["files"], "other.jsonl": EMPTY.model_dump()}},
        {"skipped_rules": [{"rule_id": "x"}]},
    ],
)  # fmt: skip
def test_unusable_summary_is_rejected(changes: dict[str, Any]) -> None:
    payload = json.loads(dump_note(SUMMARY))
    with pytest.raises(ExchangeError):
        parse_summary(json.dumps({**payload, **changes}))


@pytest.mark.parametrize(
    "changes",
    [{"format": "x"}, {"rows": 0}, {"first_ms": None}, {"note": "x"}, {"checksum": ""}],
)
def test_unusable_panel_meta_is_rejected(changes: dict[str, Any]) -> None:
    payload = json.loads(dump_note(META))
    with pytest.raises(ExchangeError):
        parse_panel_meta(json.dumps({**payload, **changes}))


@pytest.mark.parametrize("text", ["", "[]", "{"])
def test_garbage_is_rejected(text: str) -> None:
    with pytest.raises(ExchangeError):
        parse_summary(text)
    with pytest.raises(ExchangeError):
        parse_panel_meta(text)


# ---------------------------------------------------------------- 开发区终点与越界标记
def _marked(note: ReplaySummary | PanelFileMeta, **changes: Any) -> str:
    return json.dumps({**json.loads(dump_note(note)), **changes})


@pytest.mark.parametrize(("dev_end", "past"), [(HOUR_MS, False), (HOUR_MS - 1, True)])
def test_notes_carry_the_dev_end_and_whether_it_is_crossed(dev_end: int, past: bool) -> None:
    """恰好等于终点不算越界，晚一毫秒就算。"""
    changes = {"dev_end_ms": dev_end, "past_dev_end": past}
    summary, meta = (
        parse_summary(_marked(SUMMARY, **changes)),
        parse_panel_meta(_marked(META, **changes)),
    )
    assert (summary.dev_end_ms, summary.past_dev_end) == (dev_end, past)
    assert (meta.dev_end_ms, meta.past_dev_end) == (dev_end, past)
    wrong = {**changes, "past_dev_end": not past}
    for parse, note in ((parse_summary, SUMMARY), (parse_panel_meta, META)):
        with pytest.raises(ExchangeError, match="past_dev_end"):
            parse(_marked(note, **wrong))


def test_older_notes_without_the_mark_still_parse() -> None:
    for parse, note in ((parse_summary, SUMMARY), (parse_panel_meta, META)):
        payload = json.loads(dump_note(note))
        old = {k: v for k, v in payload.items() if k not in ("dev_end_ms", "past_dev_end")}
        assert parse(json.dumps(old)).dev_end_ms is None
        with pytest.raises(ExchangeError, match="要么都有"):
            parse(json.dumps({**old, "dev_end_ms": 5}))


def test_an_empty_panel_file_is_never_past_the_dev_end() -> None:
    empty = {"rows": 0, "first_ms": None, "last_ms": None, "dev_end_ms": 1}
    assert parse_panel_meta(_marked(META, **empty, past_dev_end=False)).past_dev_end is False
    with pytest.raises(ExchangeError):
        parse_panel_meta(_marked(META, **empty, past_dev_end=True))
