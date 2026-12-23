"""`UniverseCore`：成交流、断线补扫、登记与重启恢复。"""

from __future__ import annotations

from dataclasses import replace

from chain.domain import HlTrade, StreamGap
from chain.testing import (
    NOW_MS,
    default_rules,
    make_address_row,
    make_ctx,
    make_leader_row,
    make_position,
    make_position_cur,
    make_trade,
)
from chain.universe import select_census
from chain.universe.core import UniverseCore

from .core_kit import HOUR, MINUTE, RULES, addr, new_core, next_tasks, poll_ok, tier_of

# ---------------------------------------------------------------- 成交流


def _trade(tid: int, buyer: int, seller: int, size: float, offset_ms: int) -> HlTrade:
    return make_trade(tid, buyer, seller, size, ts_ms=NOW_MS + offset_ms)


def test_trades_roll_the_predicted_size_forward() -> None:
    core = new_core()
    poll_ok(core, 1, 10)
    poll_ok(core, 2, -5)
    assert core.note_trade(_trade(1, 1, 2, 3, 100), NOW_MS).sizes == {addr(1): 10, addr(2): -5}
    assert core.note_trade(_trade(2, 9, 1, 13, 200), NOW_MS).sizes == {addr(1): 13}
    assert core.note_trade(_trade(3, 1, 9, 1, 300), NOW_MS).sizes == {addr(1): 0}
    assert core.note_trade(_trade(4, 1, 1, 1, 400), NOW_MS).sizes == {addr(1): 1}
    assert core.note_trade(_trade(5, 8, 9, 0.01, 500), NOW_MS).sizes == {}


def test_event_refresh_is_debounced_and_reported_as_trade() -> None:
    core = new_core()
    poll_ok(core, 1, 10)
    core.note_trade(_trade(1, 1, 9, 0.1, 1), NOW_MS + 1)
    core.note_trade(_trade(2, 1, 9, 0.1, 2_000), NOW_MS + 2_000)
    assert core.collect_events(NOW_MS + 8_000) == 0
    assert next_tasks(core, NOW_MS + 8_000) == []
    core.collect_events(NOW_MS + 8_001)
    assert [t.category for t in next_tasks(core, NOW_MS + 8_001)] == ["event"]
    assert poll_ok(core, 1, 10.2, NOW_MS + 8_500, "event").cause == "trade"


def test_no_refresh_when_a_newer_poll_already_covers_the_trade() -> None:
    core = new_core()
    poll_ok(core, 1, 10)
    core.note_trade(_trade(1, 1, 9, 0.1, 1), NOW_MS + 1)
    poll_ok(core, 1, 10.1, NOW_MS + 3_000)
    core.collect_events(NOW_MS + 9_000)
    assert next_tasks(core, NOW_MS + 9_000) == []


def test_overflowing_events_are_counted_in_the_snapshot_for_an_hour() -> None:
    event = RULES.event.model_copy(update={"max_per_min": 2})
    core = new_core(RULES.model_copy(update={"event": event}))
    for i in range(5):
        poll_ok(core, i, 10)
        core.note_trade(_trade(i, i, 50, 0.01, 1), NOW_MS)
    assert core.collect_events(NOW_MS + 8_000) == 3
    assert core.snapshot(NOW_MS + 9_000).dropped_events_1h == 3
    for i in range(5):
        core.note_trade(_trade(10 + i, i, 50, 0.01, 20_000), NOW_MS + 20_000)
    assert core.collect_events(NOW_MS + 28_000) == 5
    assert core.snapshot(NOW_MS + 29_000).dropped_events_1h == 8
    assert core.snapshot(NOW_MS + 8_000 + HOUR).dropped_events_1h == 5


def test_cold_address_trading_big_is_checked_again_after_the_window() -> None:
    core = new_core()
    poll_ok(core, 1, 0)
    big = make_trade(1, 1, 1, 1.0)
    assert core.note_trade(big, NOW_MS + 59 * MINUTE).found == ()
    later = replace(big, ts_ms=NOW_MS + HOUR)
    assert core.note_trade(later, NOW_MS + HOUR).found == (addr(1),)
    assert core.note_trade(later, NOW_MS + HOUR).found == ()
    poll_ok(core, 1, 30, NOW_MS + HOUR, "probe")
    assert tier_of(core, 1) == "hot"


def test_full_probe_queue_rejects_without_forgetting_to_retry() -> None:
    probe = RULES.probe.model_copy(update={"max_per_min": 1, "window_min": 1})
    core = new_core(RULES.model_copy(update={"probe": probe}))
    assert core.note_trade(_trade(1, 1, 1, 1, 0), NOW_MS).found == (addr(1),)
    core.note_trade(_trade(2, 2, 2, 1, 0), NOW_MS)
    assert len(core.queues.probes) == 1
    next_tasks(core)
    core.note_trade(_trade(3, 2, 2, 1, 1), NOW_MS)
    assert list(core.queues.probes) == [addr(2)]


def test_gap_rescans_the_hot_layer_ahead_of_the_census() -> None:
    hot = [
        make_address_row(i, tier="hot", last_polled_ms=NOW_MS, last_ok_ms=NOW_MS) for i in (1, 2)
    ]
    core = new_core(RULES, *hot, make_address_row(3, tier="cold"))
    assert core.note_gap(StreamGap("BTC", NOW_MS - 5_000, NOW_MS)) == 2
    tasks = next_tasks(core)
    assert {t.category for t in tasks} == {"cold"}
    assert [t.address for t in tasks] == [*sorted([addr(1), addr(2)]), addr(3)]


# ---------------------------------------------------------------- 登记与恢复


def test_restart_requeues_unfinished_census_seeds_first() -> None:
    rows = [
        make_address_row(1, tier="cold", month_vlm_usd=5.0),
        make_address_row(2, tier="cold", month_vlm_usd=9.0),
        make_address_row(3, tier="cold", source="seed"),
        make_address_row(4, tier="cold", last_polled_ms=NOW_MS - HOUR, last_ok_ms=NOW_MS - HOUR),
    ]
    core = new_core(RULES, *rows)
    assert [t.address for t in next_tasks(core)] == [addr(3), addr(2), addr(1)]
    assert core.registry.take_dirty() == ()


def test_restart_predicts_only_from_fresh_positions() -> None:
    fresh = make_address_row(1, tier="hot", last_polled_ms=NOW_MS, last_ok_ms=NOW_MS - 180_000)
    old = make_address_row(2, tier="hot", last_polled_ms=NOW_MS, last_ok_ms=NOW_MS - 180_001)
    core = UniverseCore("BTC", RULES, default_rules().profiles)
    cur = [make_position_cur(i, make_position(i, 7), ts_ms=NOW_MS - 180_000) for i in (1, 2)]
    core.load([fresh, old], cur, NOW_MS)
    assert core.note_trade(_trade(1, 1, 2, 1, 0), NOW_MS).sizes == {addr(1): 7}
    # 过期的那个虽然不拿来推算，成交照样触发刷新。
    core.collect_events(NOW_MS + 8_000)
    assert {t.address for t in next_tasks(core, NOW_MS + 8_000)} == {addr(1), addr(2)}
    assert core.snapshot(NOW_MS).positions[0].account_value_usd == 1_000_000


def test_pinned_addresses_follow_the_rules_file() -> None:
    rules = RULES.model_copy(update={"pinned": (addr(1), addr(2))})
    rows = [make_address_row(2, tier="cold"), make_address_row(3, tier="hot", pinned=True)]
    core = new_core(rules, *rows)
    first, second, third = (core.registry.get(addr(i)) for i in (1, 2, 3))
    assert first is not None
    assert second is not None
    assert third is not None
    assert (first.source, first.tier, first.pinned) == ("manual", "hot", True)
    assert (second.source, second.tier, second.pinned) == ("leaderboard", "hot", True)
    assert not third.pinned
    assert {t.address for t in next_tasks(core)} >= {addr(1), addr(2)}


def test_leaderboard_merge_registers_updates_and_clears() -> None:
    core = new_core(RULES, make_address_row(1, tier="hot"), make_address_row(2, month_pnl_usd=5.0))
    board = [make_leader_row(1, month_pnl=100, month_vlm=1e6), make_leader_row(3, month_vlm=5e6)]
    census = select_census(board, NOW_MS, RULES)
    assert core.merge_leaderboard(board, census) == 1
    known, gone, fresh = (core.registry.get(addr(i)) for i in (1, 2, 3))
    assert known is not None
    assert gone is not None
    assert fresh is not None
    assert (known.tier, known.month_pnl_usd, known.month_vlm_usd) == ("hot", 100, 1e6)
    assert (gone.month_pnl_usd, gone.month_vlm_usd) == (None, None)
    assert (fresh.source, fresh.tier) == ("leaderboard", "cold")
    assert list(core.queues.census) == [addr(3)]


def test_tags_apply_on_the_next_retier() -> None:
    core = new_core()
    poll_ok(core, 1, 0)
    assert core.apply_tag(addr(1), "smart", "v1")
    assert not core.apply_tag(addr(9), "smart", "v1")
    assert tier_of(core, 1) == "cold"
    assert core.retier(NOW_MS) == {"cold>tail": 1}  # 空仓的只留在尾层
    row = core.registry.get(addr(1))
    assert row is not None
    assert (row.tier, row.tag, row.tag_version) == ("tail", "smart", "v1")
    # 仍被追踪：补查一次之后，开仓那一笔就认得出来，轮询一看到仓位就升进热层
    assert core.queues.state(with_profiles=False).census == (addr(1),)
    poll_ok(core, 1, 0)
    assert core.note_trade(_trade(1, 1, 9, 3.0, 5), NOW_MS).sizes == {addr(1): 0.0}
    poll_ok(core, 1, 3, NOW_MS + 9_000)
    assert tier_of(core, 1) == "hot"


def test_demotion_to_cold_stops_tracking() -> None:
    core = new_core()
    poll_ok(core, 1, 10)
    poll_ok(core, 1, 0, NOW_MS + 1)
    core.retier(NOW_MS + 1)
    assert core.note_trade(_trade(1, 1, 9, 0.01, 5), NOW_MS).sizes == {}


def test_snapshot_lists_tracked_positions_only() -> None:
    core = new_core()
    core.marks.add(make_ctx(ts_ms=NOW_MS))
    poll_ok(core, 1, 10)
    poll_ok(core, 2, 0)
    poll_ok(core, 3, 0.01)
    core.leaderboard_ok_ms = NOW_MS - 5
    snapshot = core.snapshot(NOW_MS + 180_000)
    (tracked,) = snapshot.positions
    assert (tracked.position.address, tracked.tier, tracked.last_ok_ms) == (addr(1), "hot", NOW_MS)
    assert snapshot.tier_counts == (("hot", 1), ("warm", 0), ("tail", 0), ("cold", 2))
    assert (snapshot.universe_n, snapshot.leaderboard_last_ok_ms) == (3, NOW_MS - 5)
    assert snapshot.ctx is not None
    assert core.snapshot(NOW_MS + 180_001).ctx is None
