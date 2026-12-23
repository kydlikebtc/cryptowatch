"""画像翻页时的自节流：只用自己的配额与别人用不完的额度（规格 5.1 / 5.6）。"""

from __future__ import annotations

import asyncio
import heapq
from collections import Counter
from collections.abc import Awaitable, Callable

import pytest

from chain.testing import NOW_MS, ManualClock, default_rules
from chain.universe import WeightBudget

RULES = default_rules().universe.budget
MINUTE_MS = 60_000
PAGES = 7
FULL_PAGE = (20, 100)
"""满页 2000 条：基础 20，再按每 20 条加 1。"""


class VirtualTime:
    """几个协程共用的假时间：大家都睡着了，才把时钟拨到最早醒来的那一刻。"""

    def __init__(self) -> None:
        self.clock = ManualClock(NOW_MS)
        self._sleepers: list[tuple[int, int, asyncio.Future[None]]] = []
        self._seq = 0

    async def sleep(self, seconds: float) -> None:
        self._seq += 1
        waker: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        wake_ms = self.clock.now_ms() + max(1, round(seconds * 1000))
        heapq.heappush(self._sleepers, (wake_ms, self._seq, waker))
        await waker

    async def run_until(self, end_ms: int) -> None:
        while True:
            for _ in range(10):
                await asyncio.sleep(0)
            if not self._sleepers or self._sleepers[0][0] > end_ms:
                self.clock.advance(max(0, end_ms - self.clock.now_ms()))
                return
            wake_ms, _, waker = heapq.heappop(self._sleepers)
            self.clock.advance(max(0, wake_ms - self.clock.now_ms()))
            if not waker.done():
                waker.set_result(None)


class Desk:
    """一个画像任务与每秒派发一次的轮询共用一份预算；记下每分钟各类别拿到多少。"""

    def __init__(self) -> None:
        self.time = VirtualTime()
        self.budget = WeightBudget(RULES, self.time.clock, sleep=self.time.sleep)
        self.by_minute: dict[int, Counter[str]] = {}
        self.pages_done = 0
        self.tasks: set[asyncio.Task[None]] = set()

    def start(self, job: Callable[[], Awaitable[None]]) -> None:
        async def _run() -> None:
            await job()

        self.tasks.add(asyncio.create_task(_run()))

    async def stop(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def acquire(self, cost: int, category: str) -> None:
        await self.budget.acquire(cost, category)
        minute = (self.time.clock.now_ms() - NOW_MS) // MINUTE_MS
        self.by_minute.setdefault(minute, Counter())[category] += cost

    async def profile(self) -> None:
        """一个成交很多的地址：连着几页都是满的。"""
        for _ in range(PAGES):
            for cost in FULL_PAGE:
                await self.acquire(cost, "profile")
            self.pages_done += 1

    async def polls(self) -> None:
        """像调度器那样每秒看一眼余量：热层先拿到自己的配额，剩下的全给普查。"""
        while True:
            state = self.budget.state()
            hot = min(state.available, 300 - dict(state.spent_60s)["hot"])
            cold = state.available - max(0, hot)
            for category, room in (("hot", hot), ("cold", cold)):
                for _ in range(int(room) // 2):
                    self.start(lambda name=category: self.acquire(2, name))  # type: ignore[misc]
            await self.time.sleep(1)


@pytest.fixture
async def desk() -> Desk:
    return Desk()


async def test_a_busy_address_does_not_starve_the_other_lanes(desk: Desk) -> None:
    desk.start(desk.polls)
    await desk.time.run_until(NOW_MS + 2 * MINUTE_MS)  # 先把桶用空
    desk.start(desk.profile)
    await desk.time.run_until(NOW_MS + 60 * MINUTE_MS)
    minutes = [desk.by_minute[index] for index in range(2, 60)]
    await desk.stop()

    assert min(minute["hot"] for minute in minutes) >= 280
    # 任意十分钟的均速都守住配额，至多多出一次满页的附加权重。
    ten = [sum(m["profile"] for m in minutes[i : i + 10]) for i in range(len(minutes) - 9)]
    assert max(ten) <= 20 * 10 + 100
    assert desk.pages_done == PAGES  # 慢，但做得完


async def test_spare_weight_is_used_at_full_speed(desk: Desk) -> None:
    desk.start(desk.profile)
    await desk.time.run_until(NOW_MS + 2 * MINUTE_MS)
    await desk.stop()
    assert desk.pages_done == PAGES


async def test_a_waiting_profile_reserves_nothing_but_blocks_a_second_one(desk: Desk) -> None:
    await desk.budget.acquire(180, "cold")
    await desk.budget.acquire(20, "profile")
    desk.start(lambda: desk.acquire(100, "profile"))
    await desk.time.run_until(desk.time.clock.now_ms() + 5_000)
    state = desk.budget.state()
    await desk.stop()
    assert state.available == pytest.approx(5 * RULES.rate_per_s, abs=1)
    assert dict(state.spent_60s)["profile"] == 120
    assert dict(desk.budget.state().spent_60s)["profile"] == 20  # 取消后不再占着
