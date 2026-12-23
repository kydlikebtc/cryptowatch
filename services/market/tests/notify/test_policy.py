"""调度器里的纯函数：是否该发、测试事件。"""

from __future__ import annotations

import pytest

from contract import SEVERITIES, SentinelCat, Severity, sentinel_event_id
from market.notify.dispatcher import backoff_s, build_test_event, should_send
from market.notify.retry import backoff_s as retry_backoff_s
from market.sentinel.types import ChannelCfg

from .fakes import T0, make_event, rules_cfg

ANY = ChannelCfg(min_severity=None, cats=None)


@pytest.mark.parametrize(
    ("floor", "passing"),
    [("info", ["info", "warn", "alert"]), ("warn", ["warn", "alert"]), ("alert", ["alert"])],
)
def test_default_floor_applies_when_the_channel_has_none(
    floor: Severity, passing: list[Severity]
) -> None:
    cfg = rules_cfg()
    sent = [s for s in SEVERITIES if should_send(make_event(severity=s), ANY, floor, cfg)]
    assert sent == passing


def test_channel_floor_overrides_the_default_in_both_directions() -> None:
    cfg = rules_cfg()
    strict = ChannelCfg(min_severity="alert", cats=None)
    loose = ChannelCfg(min_severity="info", cats=None)
    assert not should_send(make_event(severity="warn"), strict, "info", cfg)
    assert should_send(make_event(severity="alert"), strict, "info", cfg)
    assert should_send(make_event(severity="info"), loose, "alert", cfg)


@pytest.mark.parametrize(
    ("cats", "cat", "expected"),
    [
        (None, "options", True),
        (("structure", "market"), "market", True),
        (("structure", "market"), "options", False),
        ((), "structure", False),
    ],
)
def test_category_whitelist(
    cats: tuple[SentinelCat, ...] | None, cat: SentinelCat, expected: bool
) -> None:
    channel = ChannelCfg(min_severity=None, cats=cats)
    assert should_send(make_event(cat=cat), channel, "info", rules_cfg()) is expected


def test_rules_marked_not_for_push_are_never_sent() -> None:
    cfg = rules_cfg()
    assert cfg.rules["data_health"].notify is False  # 规则文件里唯一不外推的规则
    quiet = make_event("data_health:x", rule_id="data_health", cat="system", severity="alert")
    assert not should_send(quiet, ChannelCfg(min_severity="info", cats=None), "info", cfg)
    assert should_send(make_event(rule_id="box_breakout"), ANY, "info", cfg)


def test_unknown_rule_ids_count_as_pushable() -> None:
    event = make_event("notify_test:1", rule_id="notify_test", cat="system")
    assert should_send(event, ANY, "alert", rules_cfg())


def test_all_three_conditions_must_hold() -> None:
    cfg = rules_cfg()
    channel = ChannelCfg(min_severity="warn", cats=("structure",))
    assert should_send(make_event(severity="warn", cat="structure"), channel, "alert", cfg)
    assert not should_send(make_event(severity="info", cat="structure"), channel, "alert", cfg)
    assert not should_send(make_event(severity="alert", cat="market"), channel, "alert", cfg)


def test_backoff_is_reexported_unchanged() -> None:
    assert backoff_s is retry_backoff_s


def test_test_event_is_a_valid_alert_that_passes_any_floor() -> None:
    event = build_test_event(T0, "sentinel-rules-v1")
    assert (event.rule_id, event.cat, event.severity, event.dir) == (
        "notify_test",
        "system",
        "alert",
        0,
    )
    assert event.dedup_key == f"notify_test:{T0}"
    assert event.id == sentinel_event_id(event.dedup_key, T0)
    assert (event.ts_ms, event.rule_version, event.price) == (T0, "sentinel-rules-v1", None)
    assert "测试" in event.title  # 一看就知道是自检消息
    assert event.lines
    strictest = ChannelCfg(min_severity="alert", cats=None)
    assert should_send(event, strictest, "alert", rules_cfg())
    assert build_test_event(T0, "v") == build_test_event(T0, "v")  # 纯函数
    assert build_test_event(T0 + 1, "v").id != event.id  # 每次自检都是一条新事件
