"""内核的积木：队列、登记表索引、预测仓位、价格区间、有效时间。"""

from __future__ import annotations

import pytest

from chain.testing import (
    NOW_MS,
    ManualClock,
    default_rules,
    make_address_row,
    make_ctx,
    make_position,
    make_position_cur,
    make_trade,
    synthetic_address,
)
from chain.universe import Task
from chain.universe.marks import MarkHistory
from chain.universe.pacing import Pace, SteadyClock
from chain.universe.predicted import PredictedSizes
from chain.universe.queues import AddressQueue, WorkQueues
from chain.universe.registry import Registry

RULES = default_rules().universe
MINUTE = 60_000


# ---------------------------------------------------------------- 队列


def test_queue_is_fifo_and_deduplicated() -> None:
    queue = AddressQueue(limit=2)
    assert queue.push("a")
    assert queue.push("b")
    assert queue.push("a")
    assert not queue.push("c")
    assert list(queue) == ["a", "b"]
    assert queue.head(1) == ("a",)
    assert queue.head(-1) == ()
    queue.discard("a")
    queue.discard("zzz")
    assert "a" not in queue
    queue.replace(["x", "y", "x"])
    assert (list(queue), len(queue)) == (["x", "y"], 2)


def test_a_poll_satisfies_every_queue_the_address_is_in() -> None:
    queues = WorkQueues(probe_limit=5)
    for queue in (queues.events, queues.probes, queues.rescan, queues.census):
        queue.extend(["a", "b"])
    queues.start(Task("event", "account", "a", 2, 0))
    state = queues.state(with_profiles=True)
    assert (state.events, state.probes, state.census) == (("b",), ("b",), ("b", "b"))
    assert state.in_flight == {"a"}
    assert queues.polls_pending()
    assert queues.sizes()["polling"] == 1


# ---------------------------------------------------------------- 登记表


def test_due_index_follows_changes_of_tier_and_poll_time() -> None:
    registry = Registry(RULES)
    row = make_address_row(1, tier="tail", last_polled_ms=NOW_MS)
    registry.put(row)
    assert registry.due_rows(NOW_MS + 120_000) == ()
    registry.put(make_address_row(1, tier="hot", last_polled_ms=NOW_MS))
    assert len(registry.due_rows(NOW_MS + 120_000)) == 1
    assert len(registry.due_rows(NOW_MS + 120_000)) == 1  # 没派出去就一直在
    registry.put(make_address_row(1, tier="hot", last_polled_ms=NOW_MS + 120_000))
    assert registry.due_rows(NOW_MS + 239_999) == ()
    assert len(registry.due_rows(NOW_MS + 240_000)) == 1


def test_never_polled_cold_rows_are_not_in_the_due_index() -> None:
    registry = Registry(RULES)
    registry.put(make_address_row(1, tier="cold"))
    registry.put(make_address_row(2, tier="cold", last_polled_ms=NOW_MS))
    week = 7 * 86_400_000
    assert registry.due_rows(NOW_MS + week - 1) == ()
    assert [r.address for r in registry.due_rows(NOW_MS + week)] == [synthetic_address(2)]


def test_dirty_rows_are_taken_once_and_can_be_put_back() -> None:
    registry = Registry(RULES)
    registry.load([make_address_row(1)], ())
    assert registry.take_dirty() == ()
    changed = make_address_row(1, fail_count=1)
    registry.put(changed)
    registry.put(changed)
    rows = registry.take_dirty()
    assert rows == (changed,)
    assert registry.take_dirty() == ()
    registry.mark_dirty(rows)
    assert registry.take_dirty() == (changed,)
    assert synthetic_address(1) in registry
    assert synthetic_address(2) not in registry


# ---------------------------------------------------------------- 预测仓位


def _apply(predicted: PredictedSizes, tid: int, size: float, offset_ms: int) -> float:
    """1 号买入（size 为负则卖出）；返回成交前仓位。"""
    pair = (1, 9) if size > 0 else (9, 1)
    trade = make_trade(tid, *pair, abs(size), ts_ms=NOW_MS + offset_ms)
    return predicted.apply(trade)[synthetic_address(1)]


def test_poll_result_replays_trades_that_came_after_it() -> None:
    predicted = PredictedSizes()
    address = synthetic_address(1)
    predicted.rebase(address, NOW_MS, 10)
    assert _apply(predicted, 1, 2, 100) == 10
    assert _apply(predicted, 2, 3, 300) == 12
    assert not predicted.is_settled(address)
    # 服务端时刻 200：含第一笔、不含第二笔。
    predicted.rebase(address, NOW_MS + 200, 12.5)
    assert _apply(predicted, 3, -1, 400) == pytest.approx(15.5)
    predicted.rebase(address, NOW_MS + 500, 14.5)
    assert predicted.is_settled(address)
    assert _apply(predicted, 4, 1, 600) == pytest.approx(14.5)


def test_late_trades_continue_from_the_prediction_before_the_poll() -> None:
    predicted = PredictedSizes()
    address = synthetic_address(1)
    predicted.rebase(address, NOW_MS, 10)
    assert _apply(predicted, 1, 1, 50) == 10
    predicted.rebase(address, NOW_MS + 1_000, 14)  # 已含后到的 +1、+2
    assert _apply(predicted, 2, 1, 600) == 11
    assert _apply(predicted, 3, 2, 900) == 12
    assert _apply(predicted, 4, 1, 1_100) == 14


def test_late_trade_right_after_first_poll_is_derived_backwards() -> None:
    predicted = PredictedSizes()
    predicted.rebase(synthetic_address(1), NOW_MS, 10)
    assert _apply(predicted, 1, 4, -100) == 6
    assert _apply(predicted, 2, 1, 100) == 10


def test_replay_buffer_is_bounded_by_age() -> None:
    predicted = PredictedSizes()
    address = synthetic_address(1)
    predicted.rebase(address, NOW_MS, 0)
    _apply(predicted, 1, 1, 1)
    _apply(predicted, 2, 1, 200_000)
    predicted.rebase(address, NOW_MS, 0)  # 时刻没前进：只剩两分钟内的那笔重放
    assert _apply(predicted, 3, 1, 200_001) == 1
    predicted.drop(address)
    assert address not in predicted
    assert not predicted.is_settled(address)
    assert len(predicted) == 0


# ---------------------------------------------------------------- 价格区间


def test_mark_range_covers_both_ends_and_skips_older_minutes() -> None:
    marks = MarkHistory(180_000)
    for minute, price in enumerate([90_000, 96_000, 97_500, 97_200]):
        marks.add(make_ctx(price, ts_ms=NOW_MS + minute * MINUTE))
    marks.add(make_ctx(97_900, ts_ms=NOW_MS + 3 * MINUTE + 5))
    marks.add(make_ctx(10, ts_ms=NOW_MS))  # 比手上的旧，忽略
    prev = make_position_cur(1, make_position(1, -2, mark_price=98_000), ts_ms=NOW_MS + MINUTE + 9)
    now = NOW_MS + 4 * MINUTE
    assert marks.range_between(prev, now) == (96_000, 98_000)
    assert marks.range_between(None, now) == (None, None)
    assert marks.age_ms(now) == MINUTE - 5


def test_mark_range_without_any_price_is_none() -> None:
    marks = MarkHistory(180_000)
    assert marks.range_between(make_position_cur(1, None), NOW_MS) == (None, None)
    assert marks.age_ms(NOW_MS) is None
    marks.add(make_ctx(97_000, ts_ms=NOW_MS))
    # 冷层隔几天才复查一次：上下文过期时用留着的分钟区间。
    assert marks.range_between(make_position_cur(1, None), NOW_MS + 200_000) == (97_000, 97_000)


# ---------------------------------------------------------------- 有效时间


def test_effective_time_stops_then_slows_then_recovers() -> None:
    pace = Pace.started_at(1_000, 0.5).limited(2_000, 5_000, 60_000)
    assert pace.effective_ms(2_000) == 1_000
    assert pace.effective_ms(7_000) == 1_000
    assert pace.effective_ms(17_000) == 6_000
    assert pace.effective_ms(67_000) == 31_000
    assert pace.effective_ms(68_000) == 32_000
    for target in (1_000, 1_001, 6_000, 31_000, 31_500.5):
        at = pace.reached_at_ms(target)
        assert pace.effective_ms(at) >= target
        assert at == 7_000 or pace.effective_ms(at - 1) < target


def test_zero_factor_means_a_longer_pause() -> None:
    pace = Pace.started_at(0, 0.0).limited(0, 5_000, 60_000)
    assert pace.effective_ms(65_000) == 0
    assert pace.reached_at_ms(10) == 65_010


def test_steady_clock_maps_back_to_the_wall() -> None:
    clock = ManualClock(NOW_MS)
    steady = SteadyClock(clock)
    clock.ms = NOW_MS - 5_000
    assert steady.now_ms() == NOW_MS
    clock.ms += 1_000
    assert steady.now_ms() == NOW_MS + 1_000
    assert steady.to_wall_ms(NOW_MS + 1_000) == NOW_MS - 4_000
