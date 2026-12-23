"""`build_sentinels_block`：最近 N 条、展示顺序、按类别的窗口计数。"""

from __future__ import annotations

from contract import MAX_BLOCK_EVENTS, SENTINEL_CATS, SentinelsBlock
from contract.samples import build_sentinel_events
from market.sentinel.engine import build_sentinels_block
from market.sentinel.types import EngineCfg

from .factories import T0, H, event, with_limits

NOW = T0 + 12 * H


def test_empty_block_has_six_zero_counts(cfg: EngineCfg) -> None:
    block = build_sentinels_block([], NOW, cfg)
    assert isinstance(block, SentinelsBlock)
    assert block.events == ()
    assert [(c.cat, c.name, c.n) for c in block.counts_24h] == [
        ("structure", "结构", 0),
        ("market", "行情", 0),
        ("derivatives", "衍生品", 0),
        ("positioning", "持仓", 0),
        ("options", "期权", 0),
        ("system", "系统", 0),
    ]
    assert block.rule_version == cfg.rule_version


def test_events_are_newest_first_and_ties_break_by_id(cfg: EngineCfg) -> None:
    events = [
        event("box_breakout", "a", NOW - 3 * H),
        event("price_spike", "b", NOW - H),
        event("new_trap", "c", NOW - H),
        event("data_health", "d", NOW),
    ]
    block = build_sentinels_block(events, NOW, cfg)
    keys = [(-e.ts_ms, e.id) for e in block.events]
    assert keys == sorted(keys)
    assert block.events[0].rule_id == "data_health"
    assert block.events[-1].rule_id == "box_breakout"
    assert {e.id for e in block.events} == {e.id for e in events}


def test_block_is_capped_but_counts_cover_the_whole_window(cfg: EngineCfg) -> None:
    events = [event("price_spike", str(i), NOW - i * 60_000) for i in range(55)]
    block = build_sentinels_block(events, NOW, cfg)
    assert len(block.events) == cfg.engine.block_events == MAX_BLOCK_EVENTS
    assert block.events[0].ts_ms == NOW
    assert block.events[-1].ts_ms == NOW - 39 * 60_000
    counts = {c.cat: c.n for c in block.counts_24h}
    assert counts["market"] == 55
    assert sum(counts.values()) == 55


def test_smaller_block_limit_from_rules(cfg: EngineCfg) -> None:
    small = with_limits(cfg, block_events=3)
    events = [event("price_spike", str(i), NOW - i * 60_000) for i in range(10)]
    block = build_sentinels_block(events, NOW, small)
    assert [e.ts_ms for e in block.events] == [NOW, NOW - 60_000, NOW - 120_000]


def test_count_window_is_closed_on_the_left(cfg: EngineCfg) -> None:
    window_ms = int(cfg.engine.counts_window_h * H)
    events = [
        event("box_breakout", "edge", NOW - window_ms),
        event("box_breakout", "out", NOW - window_ms - 1),
        event("maxpain_shift", "in", NOW - H),
    ]
    block = build_sentinels_block(events, NOW, cfg)
    counts = {c.cat: c.n for c in block.counts_24h}
    assert counts == {
        "structure": 1, "market": 0, "derivatives": 0, "positioning": 0, "options": 1, "system": 0,
    }  # fmt: skip
    assert len(block.events) == 3  # 窗口外的旧事件仍可出现在列表里


def test_duplicate_ids_are_collapsed(cfg: EngineCfg) -> None:
    one = event("box_breakout", "a", NOW - H)
    block = build_sentinels_block([one, one, event("new_trap", "b", NOW)], NOW, cfg)
    assert len(block.events) == 2
    counts = {c.cat: c.n for c in block.counts_24h}
    assert (counts["structure"], counts["positioning"]) == (1, 1)


def test_input_order_does_not_change_the_block(cfg: EngineCfg) -> None:
    events = list(build_sentinel_events())
    now = max(e.ts_ms for e in events)
    forward = build_sentinels_block(events, now, cfg)
    backward = build_sentinels_block(list(reversed(events)), now, cfg)
    assert forward.model_dump_json() == backward.model_dump_json()
    assert tuple(c.cat for c in forward.counts_24h) == SENTINEL_CATS
