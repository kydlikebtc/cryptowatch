"""`UniverseCore`：轮询结果、调度与失败处理。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from chain.testing import (
    BASE_PRICE,
    NOW_MS,
    make_account,
    make_address_row,
    make_ctx,
    make_position,
    make_trade,
)
from chain.universe.core import UniverseCore

from .core_kit import (
    DAY,
    MINUTE,
    PLENTY,
    RULES,
    SECOND,
    addr,
    new_core,
    next_tasks,
    poll_ok,
    task_for,
    tier_of,
)

# ---------------------------------------------------------------- 轮询结果


def test_first_poll_registers_a_probe_and_admits_it() -> None:
    core = new_core()
    observation = poll_ok(core, 1, 10, category="probe")
    row = core.registry.get(addr(1))
    assert row is not None
    assert (row.source, row.tier, row.btc_size) == ("trades", "hot", 10)
    assert row.btc_ntl_usd == pytest.approx(10 * BASE_PRICE)
    assert (row.last_ok_ms, row.last_polled_ms, row.first_seen_ms) == (NOW_MS,) * 3
    assert observation.prev is None
    assert observation.cause == "poll"
    assert (observation.price_lo, observation.price_hi, observation.mark_price) == (None,) * 3


@pytest.mark.parametrize("size", [0, 0.5, -0.5])
def test_small_probe_goes_to_cold(size: float) -> None:
    core = new_core()
    poll_ok(core, 1, size, category="probe")
    assert tier_of(core, 1) == "cold"
    assert core.snapshot(NOW_MS).positions == ()


def test_promotion_is_immediate_and_respects_rank() -> None:
    tiers = RULES.tiers.model_copy(update={"hot_n": 1, "warm_n": 1})
    core = new_core(RULES.model_copy(update={"tiers": tiers}))
    for index, size in ((1, 50), (2, 40), (3, 30), (4, 60)):
        poll_ok(core, index, size)
    assert [tier_of(core, i) for i in (1, 2, 3, 4)] == ["hot", "warm", "tail", "hot"]
    poll_ok(core, 1, 0.1)
    assert tier_of(core, 1) == "hot"  # 降层等定期重排
    core.retier(NOW_MS)
    assert [tier_of(core, i) for i in (1, 2, 3, 4)] == ["cold", "warm", "tail", "hot"]


def test_whale_flag_follows_the_latest_notional() -> None:
    core = new_core()
    poll_ok(core, 1, -10_000_000 / BASE_PRICE - 1)
    row = core.registry.get(addr(1))
    assert row is not None
    assert row.is_whale
    poll_ok(core, 1, 1, NOW_MS + 1)
    row = core.registry.get(addr(1))
    assert row is not None
    assert not row.is_whale


def test_observation_carries_prev_state_and_price_range() -> None:
    core = new_core()
    core.marks.add(make_ctx(97_000, ts_ms=NOW_MS))
    poll_ok(core, 1, 10)
    for offset, price in ((61, 95_000), (90, 99_000), (120, 96_000)):
        core.marks.add(make_ctx(price, ts_ms=NOW_MS + offset * SECOND))
    seen = poll_ok(core, 1, 4, NOW_MS + 120 * SECOND, "event")
    assert seen.prev is not None
    assert (seen.prev.size_base, seen.cur.size_base, seen.cause) == (10, 4, "trade")
    assert (seen.mark_price, seen.price_lo, seen.price_hi) == (96_000, 95_000, 99_000)


def test_older_state_only_refreshes_the_clock() -> None:
    core = new_core()
    poll_ok(core, 1, 10, NOW_MS + 5 * SECOND)
    stale = make_account(1, make_position(1, 3), ts_ms=NOW_MS)
    assert core.absorb(stale, NOW_MS + 6 * SECOND) is None
    row = core.registry.get(addr(1))
    assert row is not None
    assert (row.btc_size, row.last_ok_ms) == (10, NOW_MS + 6 * SECOND)


# ---------------------------------------------------------------- 调度


def test_dispatched_tasks_are_not_dispatched_again() -> None:
    core = new_core(RULES, make_address_row(1, tier="hot"), make_address_row(2, tier="tail"))
    assert [t.address for t in next_tasks(core)] == [addr(1), addr(2)]
    assert next_tasks(core) == []
    assert core.has_work(NOW_MS)
    poll_ok(core, 1, 10)
    poll_ok(core, 2, 1, category="tail")
    assert not core.has_work(NOW_MS)
    assert core.has_work(NOW_MS + 120 * SECOND)
    assert [t.address for t in next_tasks(core, NOW_MS + 120 * SECOND)] == [addr(1), addr(2)]


def test_room_and_max_cost_cap_a_tick() -> None:
    core = new_core(RULES, *(make_address_row(i, tier="hot") for i in range(20)))
    assert len(core.next_tasks(NOW_MS, PLENTY, room=3)) == 3
    assert core.next_tasks(NOW_MS, PLENTY, room=-1) == []
    assert len(next_tasks(core, max_cost=9)) == 4
    assert len(next_tasks(core)) == 13


def test_profiles_run_one_at_a_time() -> None:
    core = new_core()
    core.queues.set_profiles([addr(1), addr(2)])
    assert next_tasks(core, with_profiles=False) == []
    first = next_tasks(core)
    assert [(t.kind, t.address) for t in first] == [("fills", addr(1))]
    core.queues.set_profiles([addr(1), addr(2)])
    assert next_tasks(core) == []
    core.profiled(addr(1))
    assert [t.address for t in next_tasks(core)] == [addr(2)]


# ---------------------------------------------------------------- 失败


def _fail_times(
    core: UniverseCore, index: int, times: int, category: Any = "hot", now: int = NOW_MS
) -> int:
    """每次失败之间都有别的地址成功过（接口本身是好的）。"""
    for _ in range(times):
        now += MINUTE
        poll_ok(core, 99, 10, now)
        core.fail(task_for(index, category), now)
    return now


def test_five_consecutive_failures_suspend_for_a_day() -> None:
    core = new_core(RULES, make_address_row(1, tier="hot"))
    now = _fail_times(core, 1, 4)
    row = core.registry.get(addr(1))
    assert row is not None
    assert (row.fail_count, row.suspended_until_ms) == (4, None)
    now = _fail_times(core, 1, 1, now=now)
    row = core.registry.get(addr(1))
    assert row is not None
    assert row.suspended_until_ms == now + DAY
    due = {r.address for r in core.registry.due_rows(now + DAY - 1)}
    assert addr(1) not in due
    assert addr(1) in {r.address for r in core.registry.due_rows(now + DAY)}
    poll_ok(core, 1, 5, now + DAY)
    row = core.registry.get(addr(1))
    assert row is not None
    assert (row.fail_count, row.suspended_until_ms) == (0, None)


def test_an_outage_is_not_blamed_on_the_addresses() -> None:
    """接口整体不可用时谁都不会被暂停，否则断网十分钟等于停摆一天。"""
    core = new_core(RULES, make_address_row(1, tier="hot"))
    poll_ok(core, 2, 10)
    for i in range(1, 11):
        core.fail(task_for(1), NOW_MS + i * 2 * MINUTE)
    row = core.registry.get(addr(1))
    assert row is not None
    assert row.fail_count <= 1
    assert row.suspended_until_ms is None
    assert row.last_ok_ms is None


def test_failed_census_goes_back_to_the_queue_unless_told_otherwise() -> None:
    row = make_address_row(1, tier="cold")
    core = new_core(RULES, row, replace(row, address=addr(2)))
    assert {t.address for t in next_tasks(core)} == {addr(1), addr(2)}
    core.fail(task_for(1, "cold"), NOW_MS)
    core.fail(task_for(2, "cold"), NOW_MS, retry_cold=False)
    assert [t.address for t in next_tasks(core)] == [addr(1)]


def test_suspended_census_address_leaves_the_queue() -> None:
    core = new_core(RULES, make_address_row(1, tier="cold"))
    _fail_times(core, 1, 5, "cold")
    assert len(core.queues.census) == 0


def test_failed_probe_may_be_discovered_again() -> None:
    core = new_core()
    big = make_trade(1, 5, 5, 1.0)
    assert core.note_trade(big, NOW_MS).found == (addr(5),)
    assert [t.category for t in next_tasks(core)] == ["probe"]
    assert core.note_trade(big, NOW_MS).found == ()
    core.fail(task_for(5, "probe"), NOW_MS)
    assert core.registry.get(addr(5)) is None
    assert core.note_trade(big, NOW_MS).found == (addr(5),)
