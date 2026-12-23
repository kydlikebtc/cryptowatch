"""整条链路：快照 → 规则求值 → 去重 / 限量 → 事件 → sentinels 块；多轮运行与重启恢复。"""

from __future__ import annotations

from dataclasses import replace

from contract import SENTINEL_CATS, SEVERITIES, RangeInfo, SentinelEvent, sentinel_event_id
from market.sentinel.context import context_line
from market.sentinel.engine import build_sentinels_block, evaluate_rules, run
from market.sentinel.registry import default_registry
from market.sentinel.types import DATA_KINDS, RULE_IDS, EngineCfg, Snapshot

from .factories import (
    MIN,
    T0,
    H,
    box,
    breakout,
    broken,
    range_block,
    snapshot,
    with_limits,
)
from .scenarios import NOW, busy_round

REGISTRY = default_registry()


def _round(
    now: Snapshot, prev: Snapshot | None, stored: list[SentinelEvent], cfg: EngineCfg
) -> list[SentinelEvent]:
    """运行时每一轮做的事：求值、过引擎、把新事件落库（这里是追加到 `stored`）。"""
    cands = evaluate_rules(now, prev, cfg, REGISTRY)
    fresh = run(cands, stored, now.ts_ms, cfg, context=context_line(now))
    stored.extend(fresh)
    return fresh


def test_busy_round_without_caps_yields_one_event_per_candidate(cfg: EngineCfg) -> None:
    roomy = with_limits(cfg, max_per_round=50, max_per_hour=50)
    prev, now = busy_round()
    events = _round(now, prev, [], roomy)
    assert [e.rule_id for e in events if e.rule_id != "maxpain_shift"] == [
        r for r in RULE_IDS if r != "maxpain_shift"
    ]
    assert len(events) == len(RULE_IDS) + 1
    cats = {spec.rule_id: spec.cat for spec in REGISTRY.specs}
    for item in events:
        assert item.id == sentinel_event_id(item.dedup_key, NOW)
        assert item.ts_ms == NOW
        assert item.cat == cats[item.rule_id]
        assert item.rule_version == cfg.rule_version
        assert item.context is not None
        assert item.context.startswith("4H 向上破位后第 1 小时")
    assert {e.cat for e in events} == set(SENTINEL_CATS)


def test_round_cap_keeps_the_alerts_and_drops_information_first(cfg: EngineCfg) -> None:
    prev, now = busy_round()
    events = _round(now, prev, [], cfg)
    assert len(events) == cfg.engine.max_per_round
    kept = {e.rule_id: e.severity for e in events}
    assert kept["liq_burst"] == kept["basis_extreme"] == "alert"
    assert "info" not in kept.values()  # 16 个候选里 warn 以上就有 10 个
    order = [SEVERITIES.index(e.severity) for e in events]
    assert order != sorted(order, reverse=True)  # 保留的事件仍按规则顺序，不按严重度重排


def test_whole_chain_is_deterministic(cfg: EngineCfg) -> None:
    prev, now = busy_round()
    again_prev, again_now = busy_round()
    first = _round(now, prev, [], cfg)
    second = _round(again_now, again_prev, [], cfg)
    assert [e.model_dump_json() for e in first] == [e.model_dump_json() for e in second]


def test_restart_replays_the_round_without_resending(cfg: EngineCfg) -> None:
    roomy = with_limits(cfg, max_per_round=50, max_per_hour=50)
    prev, now = busy_round()
    stored: list[SentinelEvent] = []
    assert len(_round(now, prev, stored, roomy)) == len(RULE_IDS) + 1
    # 进程重启后没有上一轮快照，只有库里取回的事件：同一轮重跑、下一分钟再跑，都不许重发。
    assert _round(now, None, stored, roomy) == []
    assert _round(replace(now, ts_ms=NOW + MIN), None, stored, roomy) == []
    assert _round(replace(now, ts_ms=NOW + 2 * MIN), now, stored, roomy) == []
    assert len(stored) == len(RULE_IDS) + 1


def test_conditions_that_persist_are_not_repeated_on_later_rounds(cfg: EngineCfg) -> None:
    roomy = with_limits(cfg, max_per_round=50, max_per_hour=50)
    prev, now = busy_round()
    stored: list[SentinelEvent] = []
    _round(now, prev, stored, roomy)
    last = now
    for minute in range(1, 6):
        current = replace(now, ts_ms=NOW + minute * MIN)
        assert _round(current, last, stored, roomy) == [], minute
        last = current


def _box_round(ts: int, four: RangeInfo | None) -> Snapshot:
    """一轮只有 4H 箱体信息的快照；`four=None` 表示这一轮没有结构数据。"""
    if four is None:
        return snapshot(ts, available=DATA_KINDS - {"structure"})
    return snapshot(ts, range_block=range_block(four))


def test_one_breakout_of_one_box_is_reported_once(cfg: EngineCfg) -> None:
    """同一箱体的同一次破位：持续、数据断档、重启、往返抖动，都只有一条事件。"""
    held = broken(breakout(1, brk_ms=T0, age_h=0.1))
    aged = broken(breakout(1, brk_ms=T0, age_h=1.1))
    rounds: list[tuple[Snapshot, bool]] = [
        (_box_round(T0 - MIN, box()), True),
        (_box_round(T0 + MIN, held), True),  # 破位出现
        (_box_round(T0 + 2 * MIN, held), True),  # 持续
        (_box_round(T0 + 3 * MIN, None), True),  # 结构数据断一轮
        (_box_round(T0 + 4 * MIN, held), True),  # 恢复：上一轮没有结构数据，不当新事件
        (_box_round(T0 + 5 * MIN, held), False),  # 进程重启（没有上一轮）
        (_box_round(T0 + 6 * MIN, box()), True),  # 计算器抖回箱内……
        (_box_round(T0 + 7 * MIN, held), True),  # ……又抖出同一次破位：规则再出候选，引擎按键去重
        (_box_round(T0 + H + 7 * MIN, aged), True),
    ]
    stored: list[SentinelEvent] = []
    prev: Snapshot | None = None
    for current, has_prev in rounds:
        _round(current, prev if has_prev else None, stored, cfg)
        prev = current
    breakouts = [e for e in stored if e.rule_id == "box_breakout"]
    assert len(breakouts) == 1
    assert breakouts[0].ts_ms == T0 + MIN
    assert breakouts[0].dedup_key == f"box_breakout:4h:{T0 - 40 * H}:up"


def test_events_feed_the_sentinels_block(cfg: EngineCfg) -> None:
    prev, now = busy_round()
    stored: list[SentinelEvent] = []
    fresh = _round(now, prev, stored, cfg)
    block = build_sentinels_block(stored, NOW + MIN, cfg)
    assert [e.id for e in block.events] == sorted(e.id for e in fresh)  # 同刻按 id 升序
    assert sum(c.n for c in block.counts_24h) == len(fresh)
    assert block.rule_version == cfg.rule_version
