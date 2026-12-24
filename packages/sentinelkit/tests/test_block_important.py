"""事件流区块里的重要事件：窗口、严重度、与「最近 40 条」无关、超出上限时的取舍。"""

from __future__ import annotations

import logging

import pytest

from contract import MAX_IMPORTANT_EVENTS, SentinelEvent
from sentinelkit import build_sentinels_block, sort_events

from .kit_fakes import MIN, T0, H, engine_cfg, event, events_named

NOW = T0 + 12 * H
LOG = "sentinel_important_truncated"


def _minor(count: int) -> list[SentinelEvent]:
    return [
        event("other_rule", f"minor{i}", NOW - i * MIN, severity="info", cat="market")
        for i in range(count)
    ]


def test_a_flood_of_minor_events_does_not_hide_important_ones() -> None:
    """低严重度事件占满「最近 40 条」时，当天较早的重要事件仍在 important 里。"""
    warn = event("above_line", "early", NOW - 20 * H)
    alert = event("above_line", "worst", NOW - 23 * H, severity="alert")
    block = build_sentinels_block([alert, *_minor(60), warn], NOW, engine_cfg())
    assert len(block.events) == 40
    assert {e.severity for e in block.events} == {"info"}
    assert block.important == (warn, alert)
    assert block.important_n_24h == 2


def test_window_is_the_counting_window_and_ids_are_deduplicated() -> None:
    edge = event("above_line", "edge", NOW - 24 * H)
    old = event("above_line", "old", NOW - 24 * H - 1)
    fresh = event("above_line", "fresh", NOW, severity="alert")
    block = build_sentinels_block([edge, old, fresh, fresh], NOW, engine_cfg())
    assert block.important == (fresh, edge), "窗口左端含，窗外的不列，重复 id 只算一次"
    assert block.important_n_24h == 2
    shorter = build_sentinels_block([edge, fresh], NOW, engine_cfg(engine={"counts_window_h": 6}))
    assert shorter.important == (fresh,)


def test_no_important_event_is_a_known_zero() -> None:
    """现行版本恒给数字：0 是「确实没有」，null 只留给旧快照。"""
    for events in ([], _minor(3)):
        block = build_sentinels_block(events, NOW, engine_cfg())
        assert (block.important, block.important_n_24h) == ((), 0)


def test_overflow_keeps_alerts_then_newest_warnings(caplog: pytest.LogCaptureFixture) -> None:
    alerts = [
        event("above_line", f"alert{i}", NOW - 20 * H - i * MIN, severity="alert") for i in range(5)
    ]
    warns = [event("above_line", f"warn{i}", NOW - i * MIN) for i in range(MAX_IMPORTANT_EVENTS)]
    with caplog.at_level(logging.INFO):
        block = build_sentinels_block([*warns, *alerts], NOW, engine_cfg())
    kept_warns = MAX_IMPORTANT_EVENTS - len(alerts)
    assert block.important == sort_events([*alerts, *warns[:kept_warns]])
    assert block.important_n_24h == MAX_IMPORTANT_EVENTS + 5
    assert events_named(caplog, LOG) == [
        {"now_ms": NOW, "total": 65, "kept": 60, "dropped_alerts": 0, "dropped_warns": 5}
    ]


def test_too_many_alerts_keep_the_newest(caplog: pytest.LogCaptureFixture) -> None:
    alerts = [
        event("above_line", f"alert{i}", NOW - i * MIN, severity="alert")
        for i in range(MAX_IMPORTANT_EVENTS + 2)
    ]
    with caplog.at_level(logging.INFO):
        block = build_sentinels_block(
            [event("above_line", "warn", NOW), *alerts], NOW, engine_cfg()
        )
    assert block.important == tuple(alerts[:MAX_IMPORTANT_EVENTS])
    assert events_named(caplog, LOG)[0]["dropped_alerts"] == 2


def test_nothing_is_logged_at_the_limit(caplog: pytest.LogCaptureFixture) -> None:
    warns = [event("above_line", f"warn{i}", NOW - i * MIN) for i in range(MAX_IMPORTANT_EVENTS)]
    with caplog.at_level(logging.DEBUG):
        block = build_sentinels_block(warns, NOW, engine_cfg())
    assert len(block.important) == block.important_n_24h == MAX_IMPORTANT_EVENTS
    assert events_named(caplog, LOG) == []
