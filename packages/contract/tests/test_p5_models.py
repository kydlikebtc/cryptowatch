"""P5 新增字段与模型的约束，以及样例对它们的覆盖。"""

from typing import Any, get_args

import pytest
from pydantic import BaseModel, ValidationError

from contract import (
    IMPORTANT_MIN_SEVERITY,
    MAX_IMPORTANT_EVENTS,
    SEVERITIES,
    DerivativesBlock,
    FlowWindow,
    HitCode,
    OiRow,
    SentinelEvent,
    SentinelsBlock,
    SignalRow,
    SignalRules,
    SqueezeBlock,
    StagePerf,
    TriggerHit,
    sentinel_event_id,
)
from contract.samples import (
    P5_BLOCKS,
    build_chain_ladder_block,
    build_chain_sentinel_events,
    build_chain_sentinel_stats_block,
    build_chain_sentinels_block,
    build_derivatives_block,
    build_ladder_block,
    build_p5_envelopes,
    build_sentinels_block,
    build_squeeze_block,
)

GENERATED_MS = 1_797_674_400_000
HOUR_MS = 3_600_000


def _dump(model: BaseModel) -> dict[str, Any]:
    data: dict[str, Any] = model.model_dump(mode="json", by_alias=True)
    return data


# ---------------------------------------------------------------- 重要事件
def _is_important(event: SentinelEvent) -> bool:
    floor = SEVERITIES.index(IMPORTANT_MIN_SEVERITY)
    return SEVERITIES.index(event.severity) >= floor


@pytest.mark.parametrize("build", [build_sentinels_block, build_chain_sentinels_block])
def test_important_sample_covers_the_window(build: Any) -> None:
    block: SentinelsBlock = build()
    since = GENERATED_MS - 24 * HOUR_MS
    listed = {e.id for e in block.important}
    assert listed >= {e.id for e in block.events if e.ts_ms >= since and _is_important(e)}
    assert all(_is_important(e) and e.ts_ms >= since for e in block.important)
    assert block.important_n_24h == len(block.important) > 0


def test_important_events_survive_a_flood_of_minor_ones() -> None:
    """样例里大单刷屏，把当天较早的一条重要事件挤出了「最近 40 条」。"""
    block = build_chain_sentinels_block()
    assert len(block.events) == 40
    outside = {e.id for e in block.important} - {e.id for e in block.events}
    assert len(outside) == 1
    assert outside < {e.id for e in build_chain_sentinel_events()}
    assert min(e.ts_ms for e in block.events) > min(e.ts_ms for e in block.important)


def test_important_constraints() -> None:
    block = _dump(build_sentinels_block())
    important = block["important"]
    minor = next(e for e in block["events"] if e["severity"] == "info")
    for patch, message in (
        ({"important": [minor]}, "warn"),
        ({"important": list(reversed(important))}, "降序"),
        ({"important": [important[0], important[0]]}, "重复"),
        ({"important_n_24h": len(important) - 1}, "important_n_24h"),
        ({"important_n_24h": None}, "null"),
    ):
        with pytest.raises(ValidationError, match=message):
            SentinelsBlock.model_validate({**block, **patch})
    known_zero = SentinelsBlock.model_validate({**block, "important": [], "important_n_24h": 0})
    assert known_zero.important_n_24h == 0


def test_important_is_capped() -> None:
    block = _dump(build_sentinels_block())
    base = block["important"][0]
    many = []
    for i in range(MAX_IMPORTANT_EVENTS + 1):
        ts_ms, key = base["ts_ms"] - i, f"box_breakout:{i}"
        many.append({**base, "ts_ms": ts_ms, "dedup_key": key, "id": sentinel_event_id(key, ts_ms)})
    full = {**block, "important": many[:-1], "important_n_24h": len(many)}
    assert len(SentinelsBlock.model_validate(full).important) == MAX_IMPORTANT_EVENTS == 60
    with pytest.raises(ValidationError, match="important"):
        SentinelsBlock.model_validate({**full, "important": many})


# ---------------------------------------------------------------- 梯度图
def test_ladder_samples_name_their_rules() -> None:
    assert build_ladder_block().rule_version == "market-rules-v1+structure-rules-v1"
    assert build_chain_ladder_block().rule_version == "chain-ladder-rules-v1"
    with pytest.raises(ValidationError, match="rule_version"):
        type(build_ladder_block()).model_validate(
            {**_dump(build_ladder_block()), "rule_version": ""}
        )


# ---------------------------------------------------------------- 衍生品
def test_total_row_names_the_missing_venue() -> None:
    total, *venues = build_derivatives_block().oi
    missing = tuple(r.venue for r in venues if r.oi_btc is None)
    assert missing == total.missing_venues == ("binance_coinm",)
    assert total.oi_btc == pytest.approx(sum(r.oi_btc for r in venues if r.oi_btc is not None))


@pytest.mark.parametrize(
    ("index", "missing", "message"),
    [
        (1, ["okx"], "total"),
        (0, ["total"], "total"),
        (0, ["okx", "bybit"], "顺序"),
        (0, ["okx", "okx"], "顺序"),
        (0, ["binance_usdm", "bybit", "okx", "binance_coinm", "hyperliquid"], "全部"),
    ],
)
def test_missing_venues_constraints(index: int, missing: list[str], message: str) -> None:
    row = _dump(build_derivatives_block().oi[index])
    with pytest.raises(ValidationError, match=message):
        OiRow.model_validate({**row, "missing_venues": missing})


def test_missing_venues_must_match_the_rows() -> None:
    """合计行说缺谁，谁那一行就必须真的没有值。旧快照缺一家就整行为 null，不点名也合法。"""
    block = _dump(build_derivatives_block())
    total, *rest = block["oi"]
    wrong = [{**total, "missing_venues": ["okx"]}, *rest]
    with pytest.raises(ValidationError, match="其实有值"):
        DerivativesBlock.model_validate({**block, "oi": wrong})
    with pytest.raises(ValidationError, match="必须有 oi_btc"):
        OiRow.model_validate({**total, "oi_btc": None})
    old: dict[str, Any] = {**total, "missing_venues": [], "oi_btc": None, "oi_usd_m": None}
    assert DerivativesBlock.model_validate({**block, "oi": [old, *rest]}).oi[0].oi_btc is None


def test_partial_total_must_name_every_missing_venue() -> None:
    """只合计了一部分场所却不说缺谁，读的人会把残缺的和当成全所合计：不许发布。"""
    block = _dump(build_derivatives_block())
    total, *rest = block["oi"]
    silent = [{**total, "missing_venues": []}, *rest]
    with pytest.raises(ValidationError, match="点名"):
        DerivativesBlock.model_validate({**block, "oi": silent})
    no_okx = [{**r, "oi_btc": None} if r["venue"] == "okx" else r for r in rest]
    with pytest.raises(ValidationError, match=r"点名.*okx"):
        DerivativesBlock.model_validate({**block, "oi": [total, *no_okx]})
    named = {**total, "missing_venues": ["okx", "binance_coinm"]}
    parsed = DerivativesBlock.model_validate({**block, "oi": [named, *no_okx]})
    assert parsed.oi[0].missing_venues == ("okx", "binance_coinm")


def test_flow_windows_sample() -> None:
    block = build_derivatives_block()
    assert tuple(w.hours for w in block.flow_windows) == (1, 4, 24)
    assert len({w.end_ms for w in block.flow_windows}) == 1
    day = block.flow_windows[2]
    spot = block.spot[0]
    assert spot.buy_24h_btc is not None
    assert spot.sell_24h_btc is not None
    assert day.spot_net_btc == spot.net_24h_btc
    assert day.spot_vol_btc == pytest.approx(spot.buy_24h_btc + spot.sell_24h_btc)


def test_flow_windows_constraints() -> None:
    block = _dump(build_derivatives_block())
    rows = block["flow_windows"]
    for bad in (rows[:2], list(reversed(rows)), [*rows, rows[0]]):
        with pytest.raises(ValidationError, match="flow_windows"):
            DerivativesBlock.model_validate({**block, "flow_windows": bad})
    assert DerivativesBlock.model_validate({**block, "flow_windows": []}).flow_windows == ()
    row = rows[0]
    one_side = {**row, "spot_net_btc": None, "spot_vol_btc": None}
    assert FlowWindow.model_validate(one_side).perp_net_btc is not None
    for patch, message in (
        ({"spot_net_btc": None}, "同时"),
        ({"perp_vol_btc": None}, "同时"),
        ({"end_ms": None}, "end_ms"),
        ({"spot_vol_btc": -1.0}, "greater than or equal to 0"),
    ):
        with pytest.raises(ValidationError, match=message):
            FlowWindow.model_validate({**row, **patch})


# ---------------------------------------------------------------- 妖币雷达
def test_trigger_hits_add_up_to_factor_scores() -> None:
    block = build_squeeze_block()
    seen: set[str] = set()
    for row in block.candidates:
        scores = _dump(row.factor_scores)
        for factor, expected in scores.items():
            hits = [h for h in row.trigger_hits if h.code.startswith(f"{factor}.")]
            assert sum(h.score for h in hits) == expected, (row.sym, row.exchange, factor)
        seen |= {h.code for h in row.trigger_hits}
    assert seen == set(get_args(HitCode)), "样例要覆盖每一种触发代码"


def test_trigger_hit_constraints() -> None:
    assert TriggerHit(code="f1.no_spot", score=20, value=None).value is None
    for patch in ({"code": "f9.moon"}, {"score": 0}, {"value": float("nan")}):
        with pytest.raises(ValidationError):
            TriggerHit.model_validate({"code": "f3.doi", "score": 8, "value": 1.0, **patch})


def test_stage_entry_sample() -> None:
    block = build_squeeze_block()
    entered = [c.stage_entered_ms for c in block.candidates]
    assert any(ms is None for ms in entered), "样例要有一行取不到进入时刻"
    assert all(ms <= block.run.finished_ms for ms in entered if ms is not None)
    assert {s.prev_stage_code for s in block.signals} >= {None, "STEALTH", "WATCH"}
    assert all(s.prev_stage_code != s.stage_code for s in block.signals)


def test_given_up_windows() -> None:
    row = next(s for s in build_squeeze_block().signals if s.given_up_h)
    assert row.outcomes.h72 is None
    assert row.given_up_h == (72,)
    data = _dump(row)
    for bad, message in (([72, 72], "升序"), ([72, 48], "升序"), ([12], "窗口"), ([4], "归因")):
        with pytest.raises(ValidationError, match=message):
            SignalRow.model_validate({**data, "given_up_h": bad})


def test_stage_perf_sample_has_both_kinds_of_samples() -> None:
    block = build_squeeze_block()
    tags = {w.sample_tag for row in block.stage_perf for w in row.by_window}
    assert "insufficient" in tags
    assert tags - {"insufficient"}
    signals = block.rules.signals
    assert {r.period_d for r in block.stage_perf} == set(signals.perf_periods_d) == {7, 90}
    for row in block.stage_perf:
        assert row.rule_version == block.rules.rule_version
        assert tuple(w.window_h for w in row.by_window) == signals.windows_h
        assert all(w.edge_pct is None for w in row.by_window)
        assert row.stage_code != "WATCH"


def test_stage_perf_constraints() -> None:
    block = build_squeeze_block()
    data = _dump(block)
    rows = data["stage_perf"]
    with pytest.raises(ValidationError, match="stage_perf"):
        SqueezeBlock.model_validate({**data, "stage_perf": [rows[0], rows[0]]})
    row = next(r for r in rows if r["by_window"][0]["sample_tag"] != "insufficient")
    window = row["by_window"][0]
    for patch, message in (
        ({"n": 0}, "greater than or equal to 1"),
        ({"period_d": 0}, "greater than 0"),
        ({"n": window["filled"] - 1}, "filled"),
        ({"by_window": [{**window, "edge_pct": 0.1}]}, "edge_pct"),
        ({"by_window": [window, window]}, "升序"),
    ):
        with pytest.raises(ValidationError, match=message):
            StagePerf.model_validate({**row, **patch})


def test_signal_rules_sample_states_the_new_keys() -> None:
    rules = build_squeeze_block().rules
    assert rules.rule_version == "v0.2"
    signals = rules.signals
    assert (signals.repeat_in_stage, signals.stage_gap_min) == (False, 30)
    for patch, message in (
        ({"stage_gap_min": -1}, "stage_gap_min"),
        ({"perf_periods_d": [0]}, "perf_periods_d"),
        ({"perf_periods_d": [7, 7]}, "升序且不重复"),
        ({"perf_periods_d": [90, 7]}, "升序且不重复"),
    ):
        with pytest.raises(ValidationError, match=message):
            SignalRules.model_validate({**_dump(signals), **patch})


# ---------------------------------------------------------------- 链上哨兵事后表现
def test_chain_sentinel_stats_sample() -> None:
    assert P5_BLOCKS == tuple(e.block for e in build_p5_envelopes()) == ("chain_sentinel_stats",)
    block = build_chain_sentinel_stats_block()
    emitted = {(e.rule_id, e.rule_version) for e in build_chain_sentinel_events()}
    assert {(r.rule_id, r.rule_version) for r in block.rows} <= emitted
    assert {r.source for r in block.rows} == {"live"}, "chain 只登记线上事件，没有长回放"
    tags = {w.sample_tag for r in block.rows for w in r.by_window}
    assert {"insufficient", "low_confidence", "ok"} == tags
