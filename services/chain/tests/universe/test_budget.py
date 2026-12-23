"""`WeightBudget`：额度上限、429 之后的暂停与半速、记账。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest

from chain.domain import BUDGET_CATEGORIES
from chain.ports import HlBudget
from chain.rules import BudgetRules
from chain.testing import NOW_MS, ManualClock, default_rules
from chain.universe import WeightBudget

from .sim import Grant, SimTime, peak_in_window

RULES: BudgetRules = default_rules().universe.budget
MINUTE_MS = 60_000


def _budget(time: SimTime, rules: BudgetRules = RULES) -> WeightBudget:
    return WeightBudget(rules, time.clock, sleep=time.sleep)


async def _spend(
    budget: WeightBudget, time: SimTime, until_ms: int, cost: int = 2, category: str = "cold"
) -> list[Grant]:
    grants: list[Grant] = []
    while time.now_ms < until_ms:
        await budget.acquire(cost, category)
        grants.append((time.now_ms, cost, category))
    return grants


def test_satisfies_the_port() -> None:
    assert isinstance(_budget(SimTime()), HlBudget)


async def test_worst_60_seconds_never_exceed_burst_plus_rate() -> None:
    time = SimTime()
    grants = await _spend(_budget(time), time, NOW_MS + 10 * MINUTE_MS)
    assert peak_in_window(grants) == 1060
    # 桶空之后的稳态正好是 860 / 分。
    steady = [g for g in grants if g[0] >= NOW_MS + 5 * MINUTE_MS]
    assert sum(cost for _, cost, _ in steady) == pytest.approx(5 * 860, abs=4)


async def test_burst_goes_out_without_waiting() -> None:
    time = SimTime()
    budget = _budget(time)
    for _ in range(100):
        await budget.acquire(2, "hot")
    assert time.slept == []
    await budget.acquire(2, "hot")
    assert time.now_ms - NOW_MS == pytest.approx(2 / RULES.rate_per_s * 1000, abs=1)


async def test_429_stops_everything_then_runs_at_half_speed() -> None:
    time = SimTime()
    budget = _budget(time)
    await _spend(budget, time, NOW_MS + 2 * MINUTE_MS)
    hit_ms = time.now_ms
    budget.note_rate_limited()

    grants = await _spend(budget, time, hit_ms + 5 * MINUTE_MS)
    resumed_ms = hit_ms + 5_000
    assert [g for g in grants if g[0] < resumed_ms] == []
    half = sum(c for ts, c, _ in grants if ts < resumed_ms + MINUTE_MS)
    assert half == pytest.approx(430, abs=4)
    after = [g for g in grants if ts_in(g, resumed_ms + MINUTE_MS, resumed_ms + 2 * MINUTE_MS)]
    assert sum(c for _, c, _ in after) == pytest.approx(860, abs=4)


def ts_in(grant: Grant, start_ms: int, end_ms: int) -> bool:
    return start_ms <= grant[0] < end_ms


async def test_429_discards_what_was_left_in_the_bucket() -> None:
    time = SimTime()
    budget = _budget(time)
    budget.note_rate_limited()
    assert budget.state().available == 0
    time.clock.advance(5_000)
    assert budget.state().available == 0
    await budget.acquire(20, "event")
    waited_ms = time.now_ms - (NOW_MS + 5_000)
    assert waited_ms == pytest.approx(20 / (RULES.rate_per_s / 2) * 1000, abs=2)


async def test_idle_time_after_a_429_still_refills_the_bucket() -> None:
    time = SimTime()
    budget = _budget(time)
    budget.note_rate_limited()
    time.clock.advance(5_000 + 10_000)
    expected = 10 * RULES.rate_per_s / 2
    assert budget.state().available == pytest.approx(expected)
    await budget.acquire(20, "event")
    assert time.slept == []
    assert budget.state().available == pytest.approx(expected - 20)


async def test_repeated_429_restarts_the_pause_instead_of_stacking() -> None:
    time = SimTime()
    budget = _budget(time)
    budget.note_rate_limited()
    time.clock.advance(3_000)
    budget.note_rate_limited()
    usage = budget.usage()
    assert usage.paused_until_ms == NOW_MS + 8_000
    assert usage.half_speed_until_ms == NOW_MS + 68_000
    assert usage.n_429_24h == 2


async def test_429_while_someone_is_waiting_for_tokens_extends_the_wait() -> None:
    clock = ManualClock(NOW_MS)
    limited: list[Callable[[], None]] = []

    async def sleep(seconds: float) -> None:
        clock.advance(round(seconds * 1000) if not limited else 100)
        if limited:
            limited.pop()()

    budget = WeightBudget(RULES, clock, sleep=sleep)
    for _ in range(10):
        await budget.acquire(20, "hot")
    limited.append(budget.note_rate_limited)
    await budget.acquire(20, "event")
    # 先等了 100 毫秒，429 之后停 5 秒，剩下的按半速补齐。
    left_ms = 20 / RULES.rate_per_s * 1000 - 100
    assert clock.now_ms() - NOW_MS == pytest.approx(100 + 5_000 + left_ms * 2, abs=3)


async def test_waiters_are_served_in_arrival_order() -> None:
    time = SimTime()
    budget = _budget(time)
    await budget.acquire(200, "cold")
    order: list[int] = []

    async def one(index: int, cost: int) -> None:
        await budget.acquire(cost, "hot")
        order.append(index)

    await asyncio.gather(*(one(i, cost) for i, cost in enumerate([100, 2, 2, 50, 2])))
    assert order == [0, 1, 2, 3, 4]


async def test_state_counts_queued_weight_as_spent() -> None:
    clock = ManualClock(NOW_MS)
    gate = asyncio.Event()

    async def sleep(seconds: float) -> None:
        await gate.wait()
        clock.advance(round(seconds * 1000) + 1)

    budget = WeightBudget(RULES, clock, sleep=sleep)
    await budget.acquire(200, "cold")
    waiter = asyncio.create_task(budget.acquire(20, "profile"))
    await asyncio.sleep(0)
    state = budget.state()
    assert dict(state.spent_60s) == {
        **dict.fromkeys(BUDGET_CATEGORIES, 0),
        "cold": 200,
        "profile": 20,
    }
    clock.advance(1_000)
    assert budget.state().available == 0  # 一秒补的 14 点已经有人排着要
    assert budget.usage().used_60s == 200  # 用量只算真正放行的
    gate.set()
    await waiter
    assert budget.usage().used_60s == 220


async def test_cancelled_waiter_gives_its_place_back() -> None:
    clock = ManualClock(NOW_MS)

    async def never(_: float) -> None:
        await asyncio.Event().wait()

    budget = WeightBudget(RULES, clock, sleep=never)
    await budget.acquire(200, "cold")
    waiter = asyncio.create_task(budget.acquire(50, "hot"))
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    clock.advance(14_000)
    assert dict(budget.state().spent_60s)["hot"] == 0
    await budget.acquire(200, "hot")


@pytest.mark.parametrize("cost", [0, -1, 201])
async def test_rejects_costs_outside_the_bucket(cost: int) -> None:
    with pytest.raises(ValueError, match=r"1\.\.200"):
        await _budget(SimTime()).acquire(cost, "hot")


async def test_rejects_unknown_category() -> None:
    with pytest.raises(ValueError, match="类别"):
        await _budget(SimTime()).acquire(2, "misc")


async def test_usage_rolls_over_60_seconds() -> None:
    time = SimTime()
    budget = _budget(time)
    await budget.acquire(20, "profile")
    time.clock.advance(30_000)
    await budget.acquire(2, "hot")
    usage = budget.usage()
    assert (usage.used_60s, dict(usage.by_category)) == (22, {"profile": 20, "hot": 2})
    assert usage.capacity == 200
    assert usage.rate_per_s == pytest.approx(860 / 60)
    assert usage.paused_until_ms is None
    assert usage.half_speed_until_ms is None
    time.clock.advance(30_000)
    assert dict(budget.usage().by_category) == {"hot": 2}


async def test_half_speed_is_visible_in_state_and_usage() -> None:
    time = SimTime()
    budget = _budget(time)
    budget.note_rate_limited()
    time.clock.advance(5_000)
    assert budget.state().rate_factor == 0.5
    assert budget.state().paused_until_ms is None
    assert budget.usage().rate_per_s == pytest.approx(RULES.rate_per_s / 2)
    time.clock.advance(60_000)
    assert budget.state().rate_factor == 1


async def test_429_count_forgets_after_a_day() -> None:
    time = SimTime()
    budget = _budget(time)
    budget.note_rate_limited()
    time.clock.advance(86_400_000)
    assert budget.usage().n_429_24h == 0


async def test_minutes_are_drained_once_and_include_idle_ones() -> None:
    time = SimTime(NOW_MS + 30_000)
    budget = _budget(time)
    await budget.acquire(20, "profile")
    await budget.acquire(2, "hot")
    budget.note_dropped(3)
    budget.note_dropped(0)
    assert budget.drain_minutes() == ()
    time.clock.advance(MINUTE_MS)
    budget.note_rate_limited()
    time.clock.advance(2 * MINUTE_MS)

    first, second, third = budget.drain_minutes()
    assert (first.ts_ms, first.used, first.peak_60s, first.dropped) == (NOW_MS, 22, 22, 3)
    assert dict(first.by_category) == {"profile": 20, "hot": 2}
    # 第二分钟没花过权重，但滚动窗口里一开始还有上一分钟的 22。
    assert (second.used, second.peak_60s, second.n_429) == (0, 22, 1)
    assert (third.used, third.peak_60s, third.n_429) == (0, 0, 0)
    assert budget.drain_minutes() == ()


async def test_minute_peak_spans_the_minute_boundary() -> None:
    time = SimTime(NOW_MS + 55_000)
    budget = _budget(time)
    await budget.acquire(150, "cold")
    time.clock.advance(10_000)
    await budget.acquire(100, "cold")
    time.clock.advance(MINUTE_MS)
    first, second = budget.drain_minutes()
    assert (first.used, first.peak_60s) == (150, 150)
    assert (second.used, second.peak_60s) == (100, 250)


async def test_clock_going_back_neither_freezes_nor_leaks_budget() -> None:
    wall = {"ms": NOW_MS}

    class WallClock:
        def now_ms(self) -> int:
            return wall["ms"]

    async def sleep(seconds: float) -> None:
        wall["ms"] += round(seconds * 1000) + 1

    budget = WeightBudget(RULES, WallClock(), sleep=sleep)
    await budget.acquire(200, "cold")
    wall["ms"] += 10_000
    assert budget.state().available == pytest.approx(10 * RULES.rate_per_s)
    wall["ms"] -= 3_600_000
    assert budget.state().available == pytest.approx(10 * RULES.rate_per_s)
    wall["ms"] += 1_000
    assert budget.state().available == pytest.approx(11 * RULES.rate_per_s)
    await budget.acquire(2, "hot")
    assert budget.drain_minutes() == ()
