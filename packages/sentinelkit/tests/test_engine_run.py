"""`run`：去重、按「规则 + 方向」冷却、每轮 / 每小时上限、上下文、确定性。"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from contract import SentinelEvent, sentinel_event_id
from sentinelkit import EngineCfg, run

from .kit_fakes import (
    MIN,
    T0,
    H,
    candidate,
    engine_cfg,
    event,
    events_named,
    registry,
    rule_cfg,
)

NOW = T0 + 30 * MIN
CFG = engine_cfg()


def _go(cands: list, recent: list | None = None, cfg: EngineCfg = CFG, **kw: Any) -> list:  # type: ignore[type-arg]
    return run(cands, recent or [], kw.pop("now_ms", NOW), cfg, registry(), **kw)


def _keys(events: list[SentinelEvent]) -> list[str]:
    return [e.dedup_key for e in events]


def test_candidate_becomes_event_with_reproducible_id_and_registered_category() -> None:
    cand = candidate("above_line", "10", severity="alert")
    (got,) = _go([cand], context="上下文一句话")
    assert got.id == sentinel_event_id("above_line:10", NOW)
    assert (got.ts_ms, got.cat, got.rule_id) == (NOW, "positioning", "above_line")
    assert (got.rule_version, got.severity, got.context) == ("kit-test-v1", "alert", "上下文一句话")
    assert (got.title, got.lines, got.kv, got.price) == (
        cand.title,
        cand.lines,
        cand.kv,
        cand.price,
    )
    (other,) = _go([candidate("other_rule", "x")])
    assert (other.cat, other.context) == ("market", None)
    assert _go([]) == []


def test_dedup_window_is_exclusive_at_the_edge_and_uses_the_latest_event() -> None:
    window_ms = CFG.rule("above_line").dedup_s * 1000
    cand = candidate("above_line", "10")
    on_edge = event("above_line", "10", NOW - window_ms)
    inside = event("above_line", "10", NOW - window_ms + 1)
    assert len(_go([cand], [on_edge])) == 1
    assert _go([cand], [inside]) == []
    assert _go([cand], [inside, on_edge]) == _go([cand], [on_edge, inside]) == []
    assert len(_go([cand], [event("above_line", "20", NOW - MIN)])) == 1  # 别的键不算


def test_same_key_twice_in_one_round_or_same_instant_never_repeats_an_id() -> None:
    loose = engine_cfg(rules={"above_line": rule_cfg(dedup_s=0, params={"line": 1.0})})
    first, second = candidate(key="a", title="第一条"), candidate(key="a", title="第二条")
    assert [e.title for e in _go([first, second], cfg=loose)] == ["第一条"]
    assert _go([first], [event(key="a", ts_ms=NOW)], loose) == []
    assert len(_go([first], [event(key="a", ts_ms=NOW - 1)], loose)) == 1


def test_cooldown_is_per_rule_and_direction() -> None:
    cooled = engine_cfg(rules={"above_line": rule_cfg(cooldown_s=60, params={"line": 1.0})})
    last = event("above_line", "a", NOW - MIN + 1, direction=1)
    assert _go([candidate(key="b", direction=1)], [last], cooled) == []
    assert len(_go([candidate(key="b", direction=-1)], [last], cooled)) == 1
    assert len(_go([candidate("other_rule", "b")], [last], cooled)) == 1
    on_edge = event("above_line", "a", NOW - MIN, direction=1)
    assert len(_go([candidate(key="b", direction=1)], [on_edge], cooled)) == 1
    both = [candidate(key="b"), candidate(key="c")]
    assert len(_go(both, [], cooled)) == 2  # 同一轮的多个候选互不冷却


def test_round_cap_keeps_higher_severity_in_original_order(
    caplog: pytest.LogCaptureFixture,
) -> None:
    tight = engine_cfg(engine={"max_per_round": 2})
    cands = [
        candidate(key="i", severity="info"),
        candidate(key="w", severity="warn"),
        candidate(key="a", severity="alert"),
    ]
    assert _keys(_go(cands, cfg=tight)) == ["above_line:w", "above_line:a"]
    (capped,) = events_named(caplog, "sentinel_event_capped")
    assert (capped["reason"], capped["dedup_key"]) == ("max_per_round", "above_line:i")


def test_hourly_cap_is_layered_by_severity() -> None:
    tight = engine_cfg(engine={"max_per_round": 2, "max_per_hour": 3})
    infos = [event("other_rule", f"o{i}", NOW - MIN - i, severity="info") for i in range(3)]
    assert _go([candidate(key="i", severity="info")], infos, tight) == []
    assert len(_go([candidate(key="w", severity="warn")], infos, tight)) == 1
    warns = [event("other_rule", f"o{i}", NOW - MIN - i, severity="warn") for i in range(3)]
    assert _go([candidate(key="w", severity="warn")], warns, tight) == []
    assert len(_go([candidate(key="a", severity="alert")], warns, tight)) == 1
    old = [event("other_rule", f"o{i}", NOW - H, severity="alert") for i in range(3)]
    assert len(_go([candidate(key="i", severity="info")], old, tight)) == 1  # 恰好一小时前的不占


def test_bad_candidates_are_dropped_one_by_one(caplog: pytest.LogCaptureFixture) -> None:
    cands = [
        candidate("made_up", "x"),  # 注册表与规则文件里都没有
        candidate(key="nl", title="两行\n标题"),
        candidate(key="px", price=-1.0),
        candidate(key="ok", price=None),
    ]
    assert _keys(_go(cands)) == ["above_line:ok"]
    reasons = [d["reason"] for d in events_named(caplog, "sentinel_candidate_dropped")]
    assert reasons == ["unknown_rule", "invalid", "invalid"]


def test_context_with_newline_is_not_attached(caplog: pytest.LogCaptureFixture) -> None:
    (got,) = _go([candidate()], context="第一行\n第二行")
    assert got.context is None
    assert events_named(caplog, "sentinel_context_rejected")


def test_drops_and_round_summary_are_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    known = event(key="dup", ts_ms=NOW - MIN)
    assert _keys(_go([candidate(key="dup"), candidate(key="new")], [known])) == ["above_line:new"]
    (dropped,) = events_named(caplog, "sentinel_candidate_dropped")
    assert (dropped["reason"], dropped["dedup_key"]) == ("dedup", "above_line:dup")
    (summary,) = events_named(caplog, "sentinel_round")
    assert (summary["candidates"], summary["emitted"], summary["dropped"]) == (2, 1, {"dedup": 1})
    assert summary["used_this_hour"] == 1


def test_deterministic_and_nothing_is_resent_after_restart() -> None:
    cands = [candidate(key="a"), candidate("other_rule", "b", severity="alert")]
    recent = [event("other_rule", "z", NOW - H)]
    before = (list(cands), list(recent))
    one, two = _go(cands, recent), _go(cands, recent)
    assert [e.model_dump_json() for e in one] == [e.model_dump_json() for e in two]
    assert (cands, recent) == before
    assert _go(cands, one) == []
    assert _go(cands, list(reversed(one)), now_ms=NOW + MIN) == []
