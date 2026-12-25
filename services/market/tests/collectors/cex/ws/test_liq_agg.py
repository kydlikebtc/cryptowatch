"""强平聚合器（纯函数）：按成交时间归桶、空分钟照出、断线缺口、迟到修订、去重、状态不可变。"""

from __future__ import annotations

import dataclasses
import logging

import pytest

from market.collectors.cex.liq_agg import (
    LiqAggConfig,
    LiqAggState,
    LiqEvent,
    LiqMeta,
    add,
    drain,
    flush,
    init_state,
    mark_gap,
    set_offline,
    set_online,
)
from market.domain_p2 import LiqBucket

T0 = 1_797_997_080_000  # 整分钟
MIN = 60_000
CFG = LiqAggConfig(grace_ms=3_000, revise_minutes=2, revise_window_ms=0)
MERGE = dataclasses.replace(CFG, revise_window_ms=3_000)
META = LiqMeta(venue="binance", symbol="BTC", lower_bound=True)


def _event(event_id: str, ts_ms: int, usd: float, *, long_side: bool) -> LiqEvent:
    return LiqEvent(event_id=event_id, ts_ms=ts_ms, usd=usd, long_side=long_side)


def _online(start_ms: int = T0 - 30_000) -> LiqAggState:
    """从上一分钟的中途启动并立即上线：第一个（不完整的）分钟之后都是完整分钟。"""
    return set_online(init_state(start_ms), start_ms, CFG)


def _drain(state: LiqAggState, now_ms: int) -> tuple[LiqAggState, tuple[LiqBucket, ...]]:
    return drain(state, now_ms, CFG, META)


def test_events_are_bucketed_by_trade_time_and_split_by_side() -> None:
    state = _online()
    state = add(state, _event("a", T0 + 1_000, 1_500.0, long_side=True), CFG)
    state = add(state, _event("b", T0 + 2_000, 400.0, long_side=False), CFG)
    state = add(state, _event("c", T0 + 59_999, 100.0, long_side=True), CFG)
    state = add(state, _event("d", T0 + MIN, 7.0, long_side=False), CFG)  # 下一分钟

    state, buckets = _drain(state, T0 + MIN + CFG.grace_ms)

    partial, full = buckets
    assert partial == LiqBucket("binance", "BTC", T0 - MIN, 0.0, 0.0, 0, False, True)
    assert full == LiqBucket("binance", "BTC", T0, 1_600.0, 400.0, 3, True, True)
    assert full.total_usd == pytest.approx(2_000.0)
    assert state.stats.events == 4


@pytest.mark.parametrize(("lost_s", "complete"), [(2.999, False), (3.0, True), (10.0, True)])
def test_a_minute_needs_the_connection_to_outlive_it_by_the_grace(
    lost_s: float, complete: bool
) -> None:
    """强平要过一秒多才推到：连接断在一分钟刚结束时，那一分钟最后几条可能还在路上，不能算完整。"""
    state, _ = _drain(_online(), T0 + CFG.grace_ms)
    state = add(state, _event("a", T0 + 30_000, 1_500.0, long_side=True), CFG)
    state = set_offline(state, T0 + MIN + round(lost_s * 1_000), CFG)

    _, buckets = _drain(state, T0 + 2 * MIN + CFG.grace_ms)

    assert [(b.open_ms, b.complete) for b in buckets] == [(T0, complete), (T0 + MIN, False)]


def test_a_minute_is_held_back_until_the_grace_period_has_passed() -> None:
    state = _online()
    _, early = _drain(state, T0 + MIN + CFG.grace_ms - 1)
    assert [b.open_ms for b in early] == [T0 - MIN]  # 上一分钟已过宽限，本分钟还没到
    _, due = _drain(state, T0 + MIN + CFG.grace_ms)
    assert [b.open_ms for b in due] == [T0 - MIN, T0]


def test_quiet_minutes_are_emitted_as_zero_and_stay_complete() -> None:
    state, first = _drain(_online(), T0 + CFG.grace_ms)
    assert [b.complete for b in first] == [False]
    state, quiet = _drain(state, T0 + 3 * MIN + CFG.grace_ms)
    assert [b.open_ms for b in quiet] == [T0, T0 + MIN, T0 + 2 * MIN]
    assert all(b.total_usd == 0.0 and b.events == 0 and b.complete for b in quiet)


def test_venue_without_sampling_reports_exact_amounts() -> None:
    meta = LiqMeta(venue="bybit", symbol="BTC", lower_bound=False)
    _, (bucket,) = drain(_online(), T0 + CFG.grace_ms, CFG, meta)
    assert (bucket.venue, bucket.lower_bound) == ("bybit", False)


def test_minutes_spanned_by_a_disconnect_are_incomplete() -> None:
    state = _online()
    state = add(state, _event("a", T0 + 5_000, 10.0, long_side=True), CFG)
    state = set_offline(state, T0 + 20_000, CFG)
    state = set_offline(state, T0 + 40_000, CFG)  # 重复调用保留最早的起点
    state, during = _drain(state, T0 + MIN + CFG.grace_ms)
    assert [(b.open_ms, b.complete, b.long_usd) for b in during] == [
        (T0 - MIN, False, 0.0),
        (T0, False, 10.0),
    ]
    state = set_online(state, T0 + MIN + 10_000, CFG)
    state, after = _drain(state, T0 + 3 * MIN + CFG.grace_ms)
    assert [(b.open_ms, b.complete) for b in after] == [(T0 + MIN, False), (T0 + 2 * MIN, True)]


def test_going_offline_revises_minutes_emitted_since_the_last_message() -> None:
    state, _ = _drain(_online(), T0 + MIN + CFG.grace_ms)  # T0 已按完整产出
    state = set_offline(state, T0 + 50_000, CFG)  # 最后一次收到报文其实在 T0 这一分钟里
    state, revised = _drain(state, T0 + MIN + CFG.grace_ms + 100)
    assert [(b.open_ms, b.complete) for b in revised] == [(T0, False)]
    assert set_online(set_online(state, T0 + 2 * MIN, CFG), T0 + 3 * MIN, CFG).offline_from is None


def test_undecodable_message_marks_its_minute_incomplete() -> None:
    state = mark_gap(_online(), T0 + 10_000, T0 + 10_000, CFG)
    _, buckets = _drain(state, T0 + MIN + CFG.grace_ms)
    assert [(b.open_ms, b.complete) for b in buckets] == [(T0 - MIN, False), (T0, False)]


def test_a_merely_late_event_reissues_the_minute_and_keeps_it_complete() -> None:
    """口径与成交聚合一致：连接没断过，迟到的那笔补上之后这一分钟就是全的。"""
    state, emitted = _drain(_online(), T0 + MIN + CFG.grace_ms)
    assert emitted[-1] == LiqBucket("binance", "BTC", T0, 0.0, 0.0, 0, True, True)

    state = add(state, _event("late", T0 + 59_000, 250.0, long_side=False), CFG)
    state, revised = _drain(state, T0 + MIN + CFG.grace_ms + 500)

    assert revised == (LiqBucket("binance", "BTC", T0, 0.0, 250.0, 1, True, True),)
    assert state.stats.revised == 1
    _, again = _drain(state, T0 + MIN + CFG.grace_ms + 900)
    assert again == ()  # 修订只重发一次


def test_late_events_within_the_window_are_merged_into_one_reissue(
    caplog: pytest.LogCaptureFixture,
) -> None:
    state, _ = drain(_online(), T0 + MIN + 3_000, MERGE, META)
    with caplog.at_level(logging.INFO):
        early: list[LiqBucket] = []
        for i in range(20):
            state = add(state, _event(f"e{i}", T0 + 50_000 + i, 10.0, long_side=True), MERGE)
            state, ready = drain(state, T0 + MIN + 3_100 + i, MERGE, META)
            early.extend(ready)
        state, revised = drain(state, T0 + MIN + 6_100, MERGE, META)
    assert early == []
    assert [(b.events, b.long_usd, b.complete) for b in revised] == [(20, 200.0, True)]
    (line,) = [r for r in caplog.records if r.getMessage() == "liq_buckets_revised"]
    ctx = line.ctx  # type: ignore[attr-defined]
    assert (ctx["open_ms"], ctx["merged"], ctx["complete_changed"]) == (T0, 20, False)


def test_an_event_seen_only_after_a_reconnect_proves_nothing() -> None:
    state, _ = _drain(_online(), T0 + MIN + CFG.grace_ms)
    state = set_offline(state, T0 + MIN + 10_000, CFG)
    state = set_online(state, T0 + MIN + 20_000, CFG)
    state = add(state, _event("late", T0 + 5_000, 250.0, long_side=True), CFG)
    _, revised = _drain(state, T0 + MIN + 21_000)
    assert [(b.open_ms, b.events, b.complete) for b in revised] == [(T0, 1, False)]


def test_pending_revisions_are_released_when_the_stream_stops() -> None:
    state, _ = drain(_online(), T0 + MIN + 3_000, MERGE, META)
    state = add(state, _event("late", T0 + 5_000, 250.0, long_side=True), MERGE)
    state, waiting = drain(state, T0 + MIN + 3_100, MERGE, META)
    assert waiting == ()
    state, released = flush(state, META)
    assert [(b.open_ms, b.events, b.complete) for b in released] == [(T0, 1, True)]
    assert flush(state, META)[1] == ()


def test_gap_found_afterwards_reemits_the_affected_minute_once() -> None:
    state, _ = _drain(_online(), T0 + MIN + CFG.grace_ms)
    state = mark_gap(state, T0 + 30_000, T0 + 30_000, CFG)
    state = mark_gap(state, T0 + 31_000, T0 + 31_000, CFG)  # 同一分钟再标一次不重复排队
    state, revised = _drain(state, T0 + MIN + CFG.grace_ms + 100)
    assert [(b.open_ms, b.complete) for b in revised] == [(T0, False)]


def test_events_older_than_the_revision_window_are_dropped_and_counted() -> None:
    state, _ = _drain(_online(), T0 + 5 * MIN + CFG.grace_ms)
    state = add(state, _event("too-late", T0 + 1_000, 99.0, long_side=True), CFG)
    state, buckets = _drain(state, T0 + 5 * MIN + CFG.grace_ms + 100)
    assert buckets == ()
    assert (state.stats.late_dropped, state.stats.events) == (1, 0)


def test_events_before_the_stream_started_are_ignored() -> None:
    state = add(_online(), _event("old", T0 - 5 * MIN, 99.0, long_side=True), CFG)
    assert (state.stats.events, state.stats.late_dropped) == (0, 0)
    _, (first,) = _drain(state, T0 + CFG.grace_ms)
    assert first.total_usd == 0.0


def test_replayed_event_is_counted_once() -> None:
    state = _online()
    event = _event("dup", T0 + 1_000, 300.0, long_side=True)
    state = add(add(state, event, CFG), event, CFG)
    _, buckets = _drain(state, T0 + MIN + CFG.grace_ms)
    assert (buckets[-1].long_usd, buckets[-1].events) == (300.0, 1)
    assert state.stats.duplicates == 1


def test_functions_never_mutate_the_state_they_are_given() -> None:
    before = _online()
    snapshot = dataclasses.replace(before)
    add(before, _event("a", T0 + 1_000, 1.0, long_side=True), CFG)
    set_offline(before, T0 + 2_000, CFG)
    mark_gap(before, T0, T0 + 1, CFG)
    _drain(before, T0 + 2 * MIN + CFG.grace_ms)
    assert before == snapshot
    with pytest.raises(dataclasses.FrozenInstanceError):
        before.next_open = 0  # type: ignore[misc]


def test_old_minutes_are_pruned_so_state_stays_bounded() -> None:
    state = _online()
    for i in range(30):
        state = add(state, _event(f"e{i}", T0 + i * MIN + 1_000, 1.0, long_side=True), CFG)
        state, _ = _drain(state, T0 + (i + 1) * MIN + CFG.grace_ms)
    assert len(state.minutes) <= CFG.revise_minutes + 1
    assert len(state.flagged) <= CFG.revise_minutes + 1


@pytest.mark.parametrize(
    "kwargs",
    [{"grace_ms": -1}, {"revise_minutes": -1}, {"revise_window_ms": -1}],
    ids=["grace", "revise", "window"],
)
def test_config_rejects_negative_values(kwargs: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="不能为负"):
        LiqAggConfig(**kwargs)


def test_event_must_carry_a_positive_amount() -> None:
    with pytest.raises(ValueError, match="usd"):
        _event("x", T0, 0.0, long_side=True)
