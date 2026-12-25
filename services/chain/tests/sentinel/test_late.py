"""迟到的事件：成交早已过去才查到的，写明实际时段、带上标记；及时查到的一个字都不变。"""

from __future__ import annotations

from typing import Final

import pytest

from chain.sentinel import (
    LATE_RULES,
    LATE_SUFFIX,
    ChainSnapshot,
    FillSpan,
    default_registry,
    is_late,
    twin_key,
    with_fill_time,
)
from contract import HlLiqEvent, SmartEvent
from sentinelkit import Candidate, EngineCfg

from .factories import MIN, NOW, H, hl_block, liq_event, smart_event, snap

LATE_AFTER: Final = 30 * MIN
FOUND: Final = NOW - MIN
"""查询发现仓位没了的时刻。"""


def _liq(cfg: EngineCfg, event: HlLiqEvent) -> tuple[Candidate, ChainSnapshot]:
    now = snap(hl=hl_block(liqs=[event]))
    rule = cfg.rule("hl_whale_liq")
    [cand] = default_registry().get("hl_whale_liq").evaluate(now, snap(NOW - MIN), rule)
    return cand, now


def _settled(
    cfg: EngineCfg, first_ms: int, last_ms: int, found_ms: int = FOUND
) -> tuple[Candidate, Candidate]:
    """（规则原来的产出，核对成交时刻之后的）。"""
    event = liq_event(ts_ms=found_ms)
    cand, now = _liq(cfg, event)
    return cand, with_fill_time(cand, now, {event.id: FillSpan(first_ms, last_ms)}, LATE_AFTER)


@pytest.mark.parametrize("ago_ms", [0, 5_000, 2 * MIN, 5 * MIN])
def test_a_promptly_found_liquidation_is_left_alone(cfg: EngineCfg, ago_ms: int) -> None:
    before, after = _settled(cfg, FOUND - ago_ms, FOUND)
    assert after is before


def test_the_times_are_written_out_just_past_five_minutes(cfg: EngineCfg) -> None:
    before, after = _settled(cfg, FOUND - 5 * MIN - 1, FOUND)
    assert after.lines == (
        before.lines[0],
        "实际强平在 12-23 07:55 – 08:01 UTC，到 12-23 08:02 UTC 才确认",
        *before.lines[1:],
    )
    assert after.dedup_key == before.dedup_key


def test_an_unknown_fill_time_changes_nothing(cfg: EngineCfg) -> None:
    """重启之后内存里没有成交时刻：照旧，不编一个。"""
    cand, now = _liq(cfg, liq_event())
    assert with_fill_time(cand, now, {}, LATE_AFTER) is cand


def test_a_wide_span_is_written_out_but_still_counts_as_fresh(cfg: EngineCfg) -> None:
    """分四步、前后近一小时，最后一步在 12 分钟前：写明时段；还在推送时效内，不算迟到。"""
    before, after = _settled(cfg, NOW - 68 * MIN, NOW - 12 * MIN)
    assert after.dedup_key == before.dedup_key
    assert after.lines[0] == before.lines[0]
    assert after.lines[1] == "实际强平在 12-23 06:54 – 07:50 UTC，到 12-23 08:02 UTC 才确认"
    assert after.lines[2:] == before.lines[1:]
    assert (after.title, after.kv, after.severity) == (before.title, before.kv, before.severity)


@pytest.mark.parametrize(("ago_ms", "late"), [(LATE_AFTER, False), (LATE_AFTER + 1, True)])
def test_the_last_fill_decides_whether_it_is_late(cfg: EngineCfg, ago_ms: int, late: bool) -> None:
    before, after = _settled(cfg, NOW - 3 * H, NOW - ago_ms)
    assert is_late(after.dedup_key) is late
    assert after.dedup_key == before.dedup_key + (LATE_SUFFIX if late else "")
    assert ("只作记录" in after.lines[1]) is late


def test_a_verdict_that_took_hours_is_late_even_if_the_drop_was_seen_at_once(
    cfg: EngineCfg,
) -> None:
    """发现得很及时，还没查到成交就睡着了，几小时后才确认。"""
    seen_ms = NOW - 2 * H
    _, after = _settled(cfg, seen_ms - 5_000, seen_ms - 5_000, found_ms=seen_ms)
    assert is_late(after.dedup_key)
    assert after.lines[1].startswith("实际强平在 12-23 06:01 UTC，到 12-23 08:02 UTC 才确认")


def test_a_span_over_midnight_names_both_days(cfg: EngineCfg) -> None:
    _, after = _settled(cfg, NOW - 9 * H, NOW - H)
    assert "12-22 23:02 – 12-23 07:02 UTC" in after.lines[1]


# ---------------------------------------------------------------- 聪明钱的动作
def _smart(cfg: EngineCfg, rule_id: str, event: SmartEvent) -> tuple[Candidate, ChainSnapshot]:
    """上一轮还没确认、这一轮确认：动作再旧也会当新消息报。"""
    pending = event.model_copy(update={"confirmed": False})
    now = snap(hl=hl_block(smart=[event]))
    prev = snap(NOW - MIN, hl=hl_block(smart=[pending], now_ms=NOW - MIN))
    [cand] = default_registry().get(rule_id).evaluate(now, prev, cfg.rule(rule_id))
    return cand, now


@pytest.mark.parametrize(
    ("rule_id", "action"), [("hl_smart_move", "close"), ("hl_smart_adjust", "reduce")]
)
def test_a_move_confirmed_hours_later_is_late(cfg: EngineCfg, rule_id: str, action: str) -> None:
    cand, now = _smart(cfg, rule_id, smart_event(action=action, ts_ms=NOW - 2 * H))
    after = with_fill_time(cand, now, {}, LATE_AFTER)
    assert after.dedup_key == cand.dedup_key + LATE_SUFFIX
    assert after.lines[1] == (
        "实际成交在 12-23 06:02 UTC，到 12-23 08:02 UTC 才确认；已过去太久，只作记录"
    )


def test_a_move_confirmed_within_the_window_is_left_alone(cfg: EngineCfg) -> None:
    cand, now = _smart(cfg, "hl_smart_move", smart_event(ts_ms=NOW - LATE_AFTER))
    assert with_fill_time(cand, now, {}, LATE_AFTER) is cand


# ---------------------------------------------------------------- 标记本身
def test_marked_and_plain_keys_point_at_each_other() -> None:
    plain = "hl_whale_liq:0123456789ab:1"
    assert twin_key(plain) == plain + LATE_SUFFIX
    assert twin_key(plain + LATE_SUFFIX) == plain
    assert not is_late(plain)


def test_the_marked_rules_exist() -> None:
    assert set(default_registry().rule_ids) >= LATE_RULES


def test_other_rules_are_never_marked(cfg: EngineCfg) -> None:
    cand = Candidate("hl_liq_magnet", 1, "info", "标题", ("一行",), (), "hl_liq_magnet:up")
    assert with_fill_time(cand, snap(), {"up": FillSpan(0, 0)}, LATE_AFTER) is cand
