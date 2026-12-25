"""P2 三个新块与 ladder-1.1：字段集合、注册、模型约束、夹具防漂移、块间数值自洽、1.0 兼容。"""

import json
import statistics
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from contract import (
    BLOCK_SPECS,
    BOOSTER_IDS,
    PHASE_CODES,
    SENTINEL_CATS,
    BlockEnvelope,
    Booster,
    Breakout,
    CatCount,
    DurationStats,
    PendingPivot,
    PhaseDuration,
    PivotLevel,
    PivotPoint,
    PivotsBlock,
    PrevRange,
    RangeBlock,
    RangeInfo,
    SentinelEvent,
    SentinelsBlock,
    Suspected,
    WaveInfo,
    WavePhase,
    WaveRange,
    WaveSegment,
    build_envelope,
    content_hash,
    parse_envelope,
    sentinel_event_id,
)
from contract.samples import (
    P2_BLOCKS,
    build_p2_envelopes,
    build_pivots_block,
    build_range_block,
    build_sentinels_block,
)

GENERATED_MS = 1_797_674_400_000
HOUR_MS = 3_600_000
PRICE = 97_412.5

SPEC_FIELDS: dict[type[BaseModel], list[str]] = {
    RangeBlock: ["range_4h", "range_1h", "wave", "rule_version"],
    RangeInfo: [
        "in_range", "start_ms", "age_h", "wait_h", "width_usd", "width_atr", "high", "low", "mid",
        "poc", "vah", "val", "pos_range_pct", "dev_state", "prev_range", "duration_stats",
        "breakout", "prior_breakout",
    ],
    PrevRange: [
        "start_ms", "end_ms", "high", "low", "mid", "width_usd", "duration_h", "exit_dir",
    ],
    DurationStats: [
        "n", "cur_h", "median_h", "mean_h", "min_h", "max_h", "vs_med_pct", "verdict",
    ],
    Breakout: [
        "dir", "brk_px", "brk_ms", "tp1", "tp2", "vol_rel", "vol_tag", "age_h",
        "in_golden_window", "ext_w", "tp1_hit", "tp2_hit", "failed", "tp1_on_break_bar",
    ],
    WaveInfo: ["wave", "phase_duration", "range", "breakout", "boosters", "history"],
    WavePhase: ["dir", "phase", "phase_code", "phase_label", "tip"],
    PhaseDuration: ["cur_h", "median_h", "n"],
    WaveRange: ["lo", "mid", "hi", "brk_up_px", "brk_dn_px"],
    Booster: ["id", "label", "value", "available", "reading"],
    WaveSegment: ["phase_code", "dir", "start_ms", "end_ms", "change_pct", "duration_h"],
    PivotsBlock: ["levels", "suspected", "rule_version"],
    PivotLevel: ["level", "timeframe", "unit_usd", "n", "confirmed", "pending"],
    PivotPoint: [
        "kind", "price", "extreme_ms", "confirmed_ms", "swing_pct", "swing_atr", "context",
    ],
    PendingPivot: ["kind", "price", "ms", "retrace_atr", "need_atr"],
    Suspected: [
        "available", "reason", "as_of_ms", "rule_version", "base_rate_all_pct",
        "base_rate_rows_pct", "fired_high", "fired_low", "models", "combos",
    ],
    SentinelsBlock: [
        "events", "counts_24h", "rule_version", "important", "important_n_24h",
    ],
    SentinelEvent: [
        "id", "ts_ms", "cat", "rule_id", "rule_version", "dir", "severity", "price", "title",
        "lines", "context", "kv", "dedup_key",
    ],
    CatCount: ["cat", "name", "n"],
}  # fmt: skip

PIVOTS_1_1_DEFAULTED = set(SPEC_FIELDS[Suspected]) - {"available", "reason"}
"""pivots-1.1 为兼容 1.0 payload 而带默认值的键（只在 Suspected 上；序列化时恒输出）。"""
SENTINELS_1_1_DEFAULTED = {"important", "important_n_24h"}
"""sentinels-1.1 为兼容 1.0 payload 而带默认值的键（序列化时恒输出）。"""
MINOR_UPGRADE_DEFAULTED: dict[type[BaseModel], set[str]] = {
    Suspected: PIVOTS_1_1_DEFAULTED,
    SentinelsBlock: SENTINELS_1_1_DEFAULTED,
    RangeInfo: {"prior_breakout"},
    Breakout: {"tp1_on_break_bar"},
    PivotPoint: {"context"},
}
"""小版本升级为兼容旧 payload 而带默认值的键（仅此几个）。"""

BUILDERS = {
    "range": build_range_block,
    "pivots": build_pivots_block,
    "sentinels": build_sentinels_block,
}
EXPECTED_SPECS = {
    "range": ("range-1.1", 60),
    "pivots": ("pivots-1.2", 900),
    "sentinels": ("sentinels-1.1", 60),
}


def _dump(model: BaseModel) -> dict[str, Any]:
    data: dict[str, Any] = model.model_dump(mode="json", by_alias=True)
    return data


@pytest.fixture(scope="module")
def envelopes(fixtures_dir: Path) -> dict[str, BlockEnvelope[Any]]:
    return {
        block: parse_envelope(block, (fixtures_dir / f"{block}.envelope.json").read_bytes())
        for block in (*P2_BLOCKS, "ladder")
    }


@pytest.mark.parametrize("model", list(SPEC_FIELDS), ids=lambda m: m.__name__)
def test_field_sets_are_locked_and_every_key_is_required(model: type[BaseModel]) -> None:
    assert list(model.model_fields) == SPEC_FIELDS[model]
    optional = {name for name, f in model.model_fields.items() if not f.is_required()}
    assert optional == MINOR_UPGRADE_DEFAULTED.get(model, set())


@pytest.mark.parametrize("block", list(EXPECTED_SPECS))
def test_registered_round_trip(block: str) -> None:
    spec = BLOCK_SPECS[block]
    assert (spec.schema_version, spec.default_cadence_s) == EXPECTED_SPECS[block]
    payload = BUILDERS[block]()
    assert isinstance(payload, spec.payload_type)
    envelope = build_envelope(block, payload, generated_ms=GENERATED_MS, cadence_s=60)
    assert parse_envelope(block, envelope.model_dump(mode="json")).payload == payload


def test_fixtures_match_generator_and_hash(
    fixtures_dir: Path, envelopes: dict[str, BlockEnvelope[Any]]
) -> None:
    built = {e.block: e for e in build_p2_envelopes()}
    assert tuple(built) == P2_BLOCKS == ("range", "pivots", "sentinels")
    for block in P2_BLOCKS:
        assert envelopes[block] == built[block], (
            "夹具过期，请运行 uv run python -m contract.samples"
        )
        raw = json.loads((fixtures_dir / f"{block}.envelope.json").read_text(encoding="utf-8"))
        assert raw["content_hash"] == content_hash(raw["payload"])
        assert raw["cadence_s"] == BLOCK_SPECS[block].default_cadence_s
        assert raw["generated_ms"] == GENERATED_MS
    assert build_p2_envelopes() == build_p2_envelopes()


# ---------------------------------------------------------------- range
def test_range_sample_is_self_consistent() -> None:
    block = build_range_block()
    box = block.range_4h
    assert box.in_range
    assert box.high is not None
    assert box.low is not None
    assert box.start_ms is not None
    assert box.width_usd == box.high - box.low
    assert box.mid == (box.high + box.low) / 2
    assert box.age_h == (GENERATED_MS - box.start_ms) / HOUR_MS
    assert box.start_ms % (4 * HOUR_MS) == 0
    assert box.pos_range_pct == pytest.approx((PRICE - box.low) / box.width_usd * 100, abs=0.005)
    assert box.val is not None
    assert box.vah is not None
    assert box.low <= box.val <= PRICE <= box.vah <= box.high
    assert box.dev_state == "inside"
    stats = box.duration_stats
    assert stats.cur_h == box.age_h
    assert stats.median_h is not None
    assert stats.vs_med_pct == pytest.approx((box.age_h / stats.median_h - 1) * 100, abs=0.005)
    assert stats.n >= 5
    assert stats.verdict
    prev = box.prev_range
    assert prev is not None
    assert prev.duration_h == (prev.end_ms - prev.start_ms) / HOUR_MS
    assert prev.end_ms < box.start_ms

    idle = block.range_1h
    assert not idle.in_range
    assert idle.prev_range is not None
    assert idle.wait_h == (GENERATED_MS - idle.prev_range.end_ms) / HOUR_MS
    assert idle.duration_stats.cur_h is None
    assert idle.duration_stats.verdict is None
    assert idle.duration_stats.median_h == statistics.median((13, 15, 18, 21, 24, 26, 31, 38, 47))


def test_breakout_levels_use_the_verified_coefficients() -> None:
    block = build_range_block()
    brk, prev = block.range_1h.breakout, block.range_1h.prev_range
    assert brk is not None
    assert prev is not None
    width = prev.width_usd
    assert brk.dir == prev.exit_dir == 1
    assert brk.brk_px == prev.high + 0.25 * width
    assert brk.tp1 == prev.high + 0.75 * width
    assert brk.tp2 == prev.high + 1.15 * width
    assert brk.brk_ms == prev.end_ms
    assert brk.age_h == (GENERATED_MS - brk.brk_ms) / HOUR_MS
    assert brk.in_golden_window == (8 <= brk.age_h <= 24)
    assert (brk.vol_rel, brk.vol_tag) == (1.82, "warm")
    assert brk.brk_px < PRICE < brk.tp1
    assert not brk.tp1_hit
    assert not brk.failed


def test_wave_sample() -> None:
    block = build_range_block()
    wave, box = block.wave, block.range_4h
    assert box.high is not None
    assert box.low is not None
    assert box.width_usd is not None
    assert (wave.wave.phase, wave.wave.phase_code, wave.wave.dir) == (2, "mature", 0)
    assert wave.breakout is None
    assert wave.range == WaveRange(
        lo=box.low,
        mid=(box.high + box.low) / 2,
        hi=box.high,
        brk_up_px=box.high + 0.25 * box.width_usd,
        brk_dn_px=box.low - 0.25 * box.width_usd,
    )
    assert tuple(b.id for b in wave.boosters) == BOOSTER_IDS
    unavailable = [b for b in wave.boosters if not b.available]
    assert [b.id for b in unavailable] == ["E_btc_qqq"]
    assert unavailable[0].value is None
    assert 0 < len(wave.history) <= 30
    starts = [seg.start_ms for seg in wave.history]
    assert starts == sorted(starts)
    for seg in wave.history:
        assert seg.duration_h == (seg.end_ms - seg.start_ms) / HOUR_MS
        assert seg.phase_code in PHASE_CODES
    assert wave.history[-1].end_ms == GENERATED_MS - int((wave.phase_duration.cur_h or 0) * HOUR_MS)


def test_range_model_constraints() -> None:
    block = _dump(build_range_block())
    with pytest.raises(ValidationError, match="in_range=true"):
        RangeInfo.model_validate({**block["range_4h"], "high": None})
    with pytest.raises(ValidationError, match="wait_h"):
        RangeInfo.model_validate({**block["range_4h"], "wait_h": 3.0})
    with pytest.raises(ValidationError, match="in_range=false"):
        RangeInfo.model_validate({**block["range_1h"], "high": 97_000.0})
    with pytest.raises(ValidationError, match="同时"):
        RangeInfo.model_validate({**block["range_1h"], "wait_h": None})
    brk = block["range_1h"]["breakout"]
    with pytest.raises(ValidationError, match="in_range=true 时 breakout"):
        RangeInfo.model_validate({**block["range_4h"], "breakout": brk})
    with pytest.raises(ValidationError, match="依次排开"):
        Breakout.model_validate({**brk, "tp2": brk["tp1"] - 1})
    with pytest.raises(ValidationError, match="依次排开"):
        Breakout.model_validate({**brk, "dir": -1})
    with pytest.raises(ValidationError, match="vol_rel"):
        Breakout.model_validate({**brk, "vol_tag": None})
    with pytest.raises(ValidationError, match=r"wave\.breakout"):
        RangeBlock.model_validate({**block, "wave": {**block["wave"], "breakout": brk}})
    wave = block["wave"]
    with pytest.raises(ValidationError, match="不对应"):
        WavePhase.model_validate({**wave["wave"], "phase": 3})
    with pytest.raises(ValidationError, match="同时"):
        WavePhase.model_validate({**wave["wave"], "phase": None})
    with pytest.raises(ValidationError, match="boosters"):
        WaveInfo.model_validate({**wave, "boosters": wave["boosters"][:-1]})
    with pytest.raises(ValidationError, match="available"):
        Booster.model_validate({**wave["boosters"][0], "available": False})
    with pytest.raises(ValidationError, match="reading"):
        Booster.model_validate({**wave["boosters"][-1], "reading": ""})
    waiting = WavePhase(dir=0, phase=None, phase_code=None, phase_label="等待新箱体", tip="")
    assert waiting.phase is None


# ---------------------------------------------------------------- pivots
def test_pivots_sample() -> None:
    block = build_pivots_block()
    assert [(lv.level, lv.timeframe, lv.n) for lv in block.levels] == [
        ("small", "4h", 2.0), ("mid", "1d", 2.0), ("large", "1w", 1.5),
    ]  # fmt: skip
    assert block.suspected == Suspected(available=False, reason="第 5 期")
    steps = {"4h": 4 * HOUR_MS, "1d": 24 * HOUR_MS, "1w": 7 * 24 * HOUR_MS}
    monday_offset = 4 * 24 * HOUR_MS
    for level in block.levels:
        assert 0 < len(level.confirmed) <= 5
        assert level.confirmed[0].swing_pct is None
        offset = monday_offset if level.timeframe == "1w" else 0
        for prev, cur in zip(level.confirmed, level.confirmed[1:], strict=False):
            assert cur.kind != prev.kind
            assert cur.swing_pct is not None
            assert cur.swing_pct == pytest.approx((cur.price / prev.price - 1) * 100, abs=0.005)
            assert (cur.swing_pct > 0) == (cur.kind == "high")
            assert cur.swing_atr is not None
            assert cur.swing_atr >= level.n
        for pivot in level.confirmed:
            assert (pivot.extreme_ms - offset) % steps[level.timeframe] == 0
            assert (pivot.confirmed_ms - offset) % steps[level.timeframe] == 0
            assert pivot.confirmed_ms <= GENERATED_MS
        pending = level.pending
        assert pending is not None
        assert pending.kind != level.confirmed[-1].kind
        assert pending.need_atr == level.n
        assert pending.retrace_atr < pending.need_atr, "回撤够了就该已确认"
        assert pending.ms > level.confirmed[-1].extreme_ms


def test_pivots_model_constraints() -> None:
    block = _dump(build_pivots_block())
    small = block["levels"][0]
    with pytest.raises(ValidationError, match="高低交替"):
        PivotLevel.model_validate({**small, "confirmed": [small["confirmed"][0]] * 2})
    with pytest.raises(ValidationError, match="升序"):
        PivotLevel.model_validate({**small, "confirmed": list(reversed(small["confirmed"]))})
    with pytest.raises(ValidationError, match="confirmed_ms"):
        PivotPoint.model_validate({**small["confirmed"][0], "confirmed_ms": 1})
    with pytest.raises(ValidationError, match="levels"):
        PivotsBlock.model_validate({**block, "levels": block["levels"][:2]})


# ---------------------------------------------------------------- sentinels
def test_sentinels_sample() -> None:
    block = build_sentinels_block()
    assert 0 < len(block.events) <= 40
    keys = [(-e.ts_ms, e.id) for e in block.events]
    assert keys == sorted(keys)
    for event in block.events:
        assert event.id == sentinel_event_id(event.dedup_key, event.ts_ms)
        assert event.ts_ms <= GENERATED_MS
        assert event.lines
        assert event.kv
        assert event.context
        assert event.dedup_key.startswith(event.rule_id)
    assert len({e.dedup_key for e in block.events}) == len(block.events)
    assert {e.severity for e in block.events} == {"info", "warn", "alert"}
    assert {e.dir for e in block.events} == {1, -1, 0}
    since = GENERATED_MS - 24 * HOUR_MS
    assert tuple(c.cat for c in block.counts_24h) == SENTINEL_CATS
    for count in block.counts_24h:
        assert count.n == sum(1 for e in block.events if e.cat == count.cat and e.ts_ms >= since)
    health = [e for e in block.events if e.rule_id == "data_health"]
    assert [(e.severity, e.cat) for e in health] == [("info", "system")]
    assert all(e.price is not None for e in health), "规则按当轮快照的现价填，不留空"


def test_sentinel_event_matches_range_and_pivot_samples() -> None:
    events = {e.rule_id: e for e in build_sentinels_block().events}
    brk = build_range_block().range_1h.breakout
    assert brk is not None
    breakout = events["box_breakout"]
    assert (breakout.ts_ms, breakout.dir) == (brk.brk_ms, brk.dir)
    assert dict(breakout.kv)["TP1"] == f"{brk.tp1:,.0f}"
    pivot = build_pivots_block().levels[0].confirmed[-1]
    assert events["pivot_confirmed"].ts_ms == pivot.confirmed_ms
    assert dict(events["pivot_confirmed"].kv)["拐点价"] == f"{pivot.price:,.0f}"


def test_sentinel_model_constraints() -> None:
    block = _dump(build_sentinels_block())
    first = block["events"][0]
    with pytest.raises(ValidationError, match="sentinel_event_id"):
        SentinelEvent.model_validate({**first, "ts_ms": first["ts_ms"] + 1})
    with pytest.raises(ValidationError, match="换行"):
        SentinelEvent.model_validate({**first, "lines": ["第一行\n第二行"]})
    with pytest.raises(ValidationError):
        SentinelEvent.model_validate({**first, "severity": "fatal"})
    with pytest.raises(ValidationError, match="降序"):
        SentinelsBlock.model_validate({**block, "events": list(reversed(block["events"]))})
    with pytest.raises(ValidationError, match="重复"):
        SentinelsBlock.model_validate({**block, "events": [first, first]})
    with pytest.raises(ValidationError, match="counts_24h"):
        SentinelsBlock.model_validate({**block, "counts_24h": block["counts_24h"][1:]})
    with pytest.raises(ValidationError):
        SentinelsBlock.model_validate({**block, "events": [first] * 41})
    assert sentinel_event_id("a", 1) != sentinel_event_id("a", 2)
    assert len(sentinel_event_id("任意键", 0)) == 16


# ---------------------------------------------------------------- ladder-1.1
