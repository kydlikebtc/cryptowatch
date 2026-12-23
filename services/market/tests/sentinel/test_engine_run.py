"""引擎核心 `run`：去重、规则冷却、每轮 / 每小时上限、上下文附加、确定性与重启恢复。"""

from __future__ import annotations

import pytest

from contract import SentinelEvent, sentinel_event_id
from market.sentinel.engine import run
from market.sentinel.types import EngineCfg

from .factories import T0, H, candidate, event, with_limits, with_rule

NOW = T0 + 30 * 60_000


def test_candidate_becomes_event_with_reproducible_id(cfg: EngineCfg) -> None:
    cand = candidate("box_breakout", "4h:100:up", severity="alert", direction=1, price=98_600.0)
    events = run([cand], [], NOW, cfg, context="4H 箱体内，现价在价值区内")
    assert len(events) == 1
    got = events[0]
    assert isinstance(got, SentinelEvent)
    assert got.id == sentinel_event_id("box_breakout:4h:100:up", NOW)
    assert (got.ts_ms, got.cat, got.rule_id) == (NOW, "structure", "box_breakout")
    assert got.rule_version == cfg.rule_version
    assert (got.dir, got.severity, got.price) == (1, "alert", 98_600.0)
    assert (got.title, got.lines, got.kv) == (cand.title, cand.lines, cand.kv)
    assert got.context == "4H 箱体内，现价在价值区内"
    assert got.dedup_key == cand.dedup_key


@pytest.mark.parametrize(
    ("rule_id", "cat"),
    [
        ("price_spike", "market"),
        ("basis_extreme", "derivatives"),
        ("new_trap", "positioning"),
        ("maxpain_shift", "options"),
        ("data_health", "system"),
    ],
)
def test_event_category_comes_from_the_rule_registration(
    cfg: EngineCfg, rule_id: str, cat: str
) -> None:
    events = run([candidate(rule_id, "k")], [], NOW, cfg)
    assert [e.cat for e in events] == [cat]
    assert events[0].context is None


def test_no_candidates_no_events(cfg: EngineCfg) -> None:
    assert run([], [event("box_breakout", "x", NOW - H)], NOW, cfg) == []


# ---------------------------------------------------------------- 去重
def test_same_key_within_dedup_window_is_dropped(cfg: EngineCfg) -> None:
    dedup_ms = cfg.rule("box_breakout").dedup_s * 1000
    cand = candidate("box_breakout", "4h:100:up")
    inside = event("box_breakout", "4h:100:up", NOW - dedup_ms + 1)
    assert run([cand], [inside], NOW, cfg) == []


def test_dedup_window_boundary_is_exclusive(cfg: EngineCfg) -> None:
    dedup_ms = cfg.rule("box_breakout").dedup_s * 1000
    cand = candidate("box_breakout", "4h:100:up")
    on_edge = event("box_breakout", "4h:100:up", NOW - dedup_ms)
    assert len(run([cand], [on_edge], NOW, cfg)) == 1


def test_dedup_uses_the_latest_event_of_that_key(cfg: EngineCfg) -> None:
    dedup_ms = cfg.rule("box_breakout").dedup_s * 1000
    cand = candidate("box_breakout", "4h:100:up")
    old = event("box_breakout", "4h:100:up", NOW - dedup_ms - H)
    fresh = event("box_breakout", "4h:100:up", NOW - H)
    assert run([cand], [fresh, old], NOW, cfg) == []
    assert run([cand], [old, fresh], NOW, cfg) == []
    assert len(run([cand], [old], NOW, cfg)) == 1


def test_different_key_of_same_rule_is_not_deduped(cfg: EngineCfg) -> None:
    other = event("box_breakout", "1h:100:up", NOW - H)
    events = run([candidate("box_breakout", "4h:100:up")], [other], NOW, cfg)
    assert [e.dedup_key for e in events] == ["box_breakout:4h:100:up"]


def test_duplicate_keys_in_one_round_keep_the_first(cfg: EngineCfg) -> None:
    first = candidate("box_breakout", "4h:100:up", title="第一条")
    second = candidate("box_breakout", "4h:100:up", title="第二条")
    events = run([first, second], [], NOW, cfg)
    assert [e.title for e in events] == ["第一条"]


def test_zero_dedup_still_never_repeats_an_id(cfg: EngineCfg) -> None:
    loose = with_rule(cfg, "box_breakout", dedup_s=0)
    cand = candidate("box_breakout", "4h:100:up")
    assert len(run([cand, cand], [], NOW, loose)) == 1
    same_instant = event("box_breakout", "4h:100:up", NOW)
    assert run([cand], [same_instant], NOW, loose) == []
    earlier = event("box_breakout", "4h:100:up", NOW - 1)
    assert len(run([cand], [earlier], NOW, loose)) == 1


# ---------------------------------------------------------------- 规则冷却
def test_rule_cooldown_blocks_other_keys_of_the_same_rule(cfg: EngineCfg) -> None:
    cooldown_ms = cfg.rule("price_spike").cooldown_s * 1000
    assert cooldown_ms > 0
    # 冷却按「规则 + 方向」计（评审 S-08）：同方向、不同去重键的候选被压住
    last = event("price_spike", "up:1", NOW - cooldown_ms + 1, direction=1)
    assert run([candidate("price_spike", "up:2", direction=1)], [last], NOW, cfg) == []


def test_rule_cooldown_boundary_is_exclusive(cfg: EngineCfg) -> None:
    cooldown_ms = cfg.rule("price_spike").cooldown_s * 1000
    last = event("price_spike", "up:1", NOW - cooldown_ms, direction=1)
    assert len(run([candidate("price_spike", "up:2", direction=1)], [last], NOW, cfg)) == 1


def test_cooldown_does_not_leak_across_rules(cfg: EngineCfg) -> None:
    last = event("price_spike", "up:1", NOW - 1000)
    assert len(run([candidate("liq_burst", "long:2")], [last], NOW, cfg)) == 1


def test_cooldown_only_looks_at_previous_rounds(cfg: EngineCfg) -> None:
    cands = [candidate("price_spike", "up:1"), candidate("price_spike", "down:2")]
    assert len(run(cands, [], NOW, cfg)) == 2  # 同一轮的多个候选互不冷却


def test_zero_cooldown_means_unlimited(cfg: EngineCfg) -> None:
    assert cfg.rule("target_hit").cooldown_s == 0
    last = event("target_hit", "4h:1:tp1", NOW - 1000)
    assert len(run([candidate("target_hit", "4h:1:tp2")], [last], NOW, cfg)) == 1


def test_state_flapping_is_held_back_by_cooldown(cfg: EngineCfg) -> None:
    """波段阶段来回抖动：每次进入的去重键不同，靠规则冷却压住。"""
    calm = with_rule(cfg, "wave_phase", cooldown_s=3600)
    first = run([candidate("wave_phase", f"mature:{T0}")], [], NOW, calm)
    back = run([candidate("wave_phase", f"forming:{T0 + H}")], first, NOW + 10 * 60_000, calm)
    again = run([candidate("wave_phase", f"mature:{T0 + 2 * H}")], first, NOW + 20 * 60_000, calm)
    later = run([candidate("wave_phase", f"mature:{T0 + 2 * H}")], first, NOW + 3_600_000, calm)
    assert (len(first), back, again, len(later)) == (1, [], [], 1)


# ---------------------------------------------------------------- 总量上限
def test_round_cap_keeps_higher_severity_in_original_order(cfg: EngineCfg) -> None:
    tight = with_limits(cfg, max_per_round=3)
    cands = [
        candidate("target_hit", "a", severity="info"),
        candidate("box_breakout", "b", severity="warn"),
        candidate("target_hit", "c", severity="info"),
        candidate("liq_burst", "d", severity="alert"),
        candidate("breakout_failed", "e", severity="warn"),
        candidate("box_breakout", "f", severity="alert"),
    ]
    events = run(cands, [], NOW, tight)
    assert [e.dedup_key.split(":")[1] for e in events] == ["b", "d", "f"]
    assert [e.severity for e in events] == ["warn", "alert", "alert"]


def test_round_cap_breaks_ties_by_candidate_order(cfg: EngineCfg) -> None:
    tight = with_limits(cfg, max_per_round=2)
    cands = [candidate("target_hit", str(i), severity="info") for i in range(5)]
    assert [e.dedup_key for e in run(cands, [], NOW, tight)] == ["target_hit:0", "target_hit:1"]


def test_hourly_cap_counts_recent_events(cfg: EngineCfg) -> None:
    tight = with_limits(cfg, max_per_round=5, max_per_hour=6)
    recent = [event("target_hit", f"old{i}", NOW - 10 * 60_000 - i) for i in range(4)]
    cands = [
        candidate("new_trap", "a", severity="info"),
        candidate("new_trap", "b", severity="info"),
        candidate("trap_state", "c", severity="alert"),
        candidate("cvd_divergence", "d", severity="warn"),
    ]
    events = run(cands, recent, NOW, tight)
    assert [e.dedup_key for e in events] == ["trap_state:c", "cvd_divergence:d"]


def test_hourly_cap_ignores_events_older_than_an_hour(cfg: EngineCfg) -> None:
    tight = with_limits(cfg, max_per_round=5, max_per_hour=5)
    stale = [event("target_hit", f"old{i}", NOW - 3_600_000) for i in range(5)]  # 恰好一小时前
    assert len(run([candidate("new_trap", "a")], stale, NOW, tight)) == 1
    busy = [event("target_hit", f"old{i}", NOW - 3_600_000 + 1) for i in range(5)]
    assert run([candidate("new_trap", "a")], busy, NOW, tight) == []


def test_deduped_candidates_do_not_consume_the_cap(cfg: EngineCfg) -> None:
    tight = with_limits(cfg, max_per_round=1, max_per_hour=30)
    known = event("box_breakout", "dup", NOW - 60_000, severity="alert")
    cands = [candidate("box_breakout", "dup", severity="alert"), candidate("new_trap", "fresh")]
    assert [e.dedup_key for e in run(cands, [known], NOW, tight)] == ["new_trap:fresh"]


# ---------------------------------------------------------------- 健壮性
def test_unknown_rule_candidate_is_dropped(cfg: EngineCfg) -> None:
    events = run([candidate("made_up", "x"), candidate("new_trap", "y")], [], NOW, cfg)
    assert [e.rule_id for e in events] == ["new_trap"]


def test_malformed_candidate_does_not_break_the_round(cfg: EngineCfg) -> None:
    bad_text = candidate("new_trap", "nl", title="两行\n标题")
    bad_price = candidate("new_trap", "px", price=-1.0)
    good = candidate("new_trap", "ok", price=None)
    events = run([bad_text, bad_price, good], [], NOW, cfg)
    assert [e.dedup_key for e in events] == ["new_trap:ok"]
    assert events[0].price is None


def test_context_with_newline_is_not_attached(cfg: EngineCfg) -> None:
    events = run([candidate("new_trap", "a")], [], NOW, cfg, context="第一行\n第二行")
    assert len(events) == 1
    assert events[0].context is None


def test_inputs_are_not_mutated_and_order_of_recent_does_not_matter(cfg: EngineCfg) -> None:
    cands = [candidate("box_breakout", str(i)) for i in range(4)]
    recent = [event("box_breakout", str(i), NOW - (i + 1) * 60_000) for i in range(2)]
    recent += [event("price_spike", "up:9", NOW - 5 * 60_000)]
    before = (list(cands), list(recent))
    baseline = run(cands, recent, NOW, cfg)
    shuffled = [recent[1], recent[2], recent[0]]
    assert run(tuple(cands), tuple(shuffled), NOW, cfg) == baseline
    assert (cands, recent) == before
    assert [e.dedup_key for e in baseline] == ["box_breakout:2", "box_breakout:3"]


# ---------------------------------------------------------------- 确定性与重启恢复
def test_run_is_deterministic(cfg: EngineCfg) -> None:
    cands = [candidate("box_breakout", "a"), candidate("liq_burst", "b", severity="alert")]
    recent = [event("target_hit", "t", NOW - H)]
    one = run(cands, recent, NOW, cfg, context="上下文")
    two = run(cands, recent, NOW, cfg, context="上下文")
    assert [e.model_dump_json() for e in one] == [e.model_dump_json() for e in two]
    assert [e.id for e in one] == [sentinel_event_id(c.dedup_key, NOW) for c in cands]


def test_restart_does_not_resend_what_is_already_stored(cfg: EngineCfg) -> None:
    cands = [
        candidate("box_breakout", "4h:1:up"),
        candidate("price_spike", f"up:{T0}"),
        candidate("price_spike", f"down:{T0}"),
        candidate("data_health", "deribit.rest", severity="info"),
    ]
    first = run(cands, [], NOW, cfg)
    assert len(first) == 4
    # 进程重启：同一轮重跑、以及下一轮（条件仍成立）都只拿到库里取回的事件，不许重发。
    assert run(cands, first, NOW, cfg) == []
    assert run(cands, list(reversed(first)), NOW + 60_000, cfg) == []
