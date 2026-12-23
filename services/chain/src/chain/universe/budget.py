"""权重预算的硬闸 `WeightBudget`（规格 5.1），`chain.ports.HlBudget` 的实现。"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import Final

from chain.domain import BUDGET_CATEGORIES, BudgetCategory, BudgetMinute, BudgetUsage
from chain.rules import BudgetRules
from chain.universe.ledger import BudgetLedger
from chain.universe.pacing import Pace, QuotaPacer, SteadyClock
from chain.universe.types import BudgetState
from common.clock import Clock
from common.logging import get_logger
from netkit import TokenBucket

__all__ = ["WeightBudget"]

_log = get_logger(__name__)
_MS: Final = 1000
_BY_NAME: Final[dict[str, BudgetCategory]] = {name: name for name in BUDGET_CATEGORIES}
_PACED: Final[BudgetCategory] = "profile"
_SLACK_CHECK_S: Final = 1.0
"""画像等着轮到自己时，隔多久看一次桶里有没有富余。"""


class WeightBudget:
    """令牌桶（`netkit.TokenBucket` 按权重 acquire）+ 429 之后的暂停与半速 + 逐分钟记账。

    全进程只建一个实例；先到先得（FIFO），类别只用于记账，`profile` 除外（见 `_wait_turn`）。
    任意 60 秒窗口内放行的权重 ≤ `burst + rate_per_min`。

    暂停与半速靠「有效时间」实现：令牌桶看到的时钟在暂停期间停住、半速期间按倍率变慢，桶本身
    不用改。收到 429 时桶里剩下的额度一并作废，避免恢复的瞬间又一次放出一大批。
    """

    def __init__(
        self,
        rules: BudgetRules,
        clock: Clock,
        *,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        """`sleep` 供测试注入；None 用 `asyncio.sleep`。"""
        self._rules = rules
        self._clock = SteadyClock(clock)
        self._sleep = sleep or asyncio.sleep
        now = self._clock.now_ms()
        self._pace = Pace.started_at(now, rules.half_speed_factor)
        self._ledger = BudgetLedger(self._clock.to_wall_ms(now))
        self._queued: Counter[BudgetCategory] = Counter()
        self._pacer = QuotaPacer(rules.quotas_per_min.profile)
        self._waiting_turn = 0
        """`_queued` 里还没轮到、因而不占额度的那部分。"""
        self._lock = asyncio.Lock()
        self._bucket = self._new_bucket()
        self._bucket_outdated = False
        # 桶内余额的镜像：`TokenBucket` 不提供查询，用同一条公式在每次放行时更新。
        self._level = float(rules.burst)
        self._level_at_ms = self._pace.effective_ms(now)

    async def acquire(self, cost: int, category: str) -> None:
        """见 `HlBudget.acquire`。"""
        name = _BY_NAME.get(category)
        if name is None:
            raise ValueError(f"不认识的预算类别: {category!r}")
        if not 1 <= cost <= self._rules.burst:
            raise ValueError(f"cost 必须在 1..{self._rules.burst} 之间: {cost}")
        asked_ms = self._clock.now_ms()
        self._queued[name] += cost
        try:
            if name == _PACED:
                await self._wait_turn(cost)
            async with self._lock:
                await self._wait_pause()
                if self._bucket_outdated:
                    await self._rebuild_bucket()
                await self._bucket.acquire(cost)
                await self._wait_pause()  # 等额度期间可能又收到 429
                self._grant(cost, name, asked_ms)
        finally:
            self._queued[name] -= cost

    def note_rate_limited(self) -> None:
        """见 `HlBudget.note_rate_limited`；暂停期间再次收到 429 时从头计时，不叠加。"""
        now = self._clock.now_ms()
        rules = self._rules
        self._pace = self._pace.limited(
            now, round(rules.pause_s * _MS), round(rules.half_speed_s * _MS)
        )
        discarded = self._refilled_level(now)
        self._level = 0.0
        self._level_at_ms = self._pace.effective_ms(now)
        self._bucket_outdated = True
        used, by_category = self._ledger.window(now)
        _log.warning(
            "hl_budget_rate_limited",
            n_429_24h=self._ledger.note_429(now, self._clock.to_wall_ms(now)),
            paused_until_ms=self._clock.to_wall_ms(self._pace.pause_until_ms),
            half_speed_until_ms=self._clock.to_wall_ms(self._pace.half_until_ms),
            used_60s=used,
            by_category=dict(by_category),
            queued=sum(self._queued.values()),
            discarded=round(discarded, 1),
        )

    def usage(self) -> BudgetUsage:
        """见 `HlBudget.usage`。暂停期间 `rate_per_s` 已经按半速给。"""
        now = self._clock.now_ms()
        used, by_category = self._ledger.window(now)
        return BudgetUsage(
            ts_ms=self._clock.to_wall_ms(now),
            used_60s=used,
            by_category=dict(by_category),
            rate_per_s=self._rules.rate_per_s * self._pace.factor_at(now),
            capacity=float(self._rules.burst),
            paused_until_ms=self._until(now, self._pace.pause_until_ms),
            half_speed_until_ms=self._until(now, self._pace.half_until_ms),
            n_429_24h=self._ledger.limited_24h(now),
        )

    def state(self) -> BudgetState:
        """给 `plan` 用的额度状况。

        正在 `acquire` 里排队的权重视同已经花掉：否则调度器会把同一份额度再派一遍。还没轮到的画像
        只计入它自己的类别（不再派第二个），不预占别人的额度。
        """
        now = self._clock.now_ms()
        _, by_category = self._ledger.window(now)
        spent = tuple(
            (name, by_category.get(name, 0) + self._queued[name]) for name in BUDGET_CATEGORIES
        )
        return BudgetState(
            available=0.0 if self._pace.is_paused(now) else self._free(now),
            spent_60s=spent,
            paused_until_ms=self._until(now, self._pace.pause_until_ms),
            rate_factor=self._pace.factor_at(now),
        )

    def note_dropped(self, count: int = 1) -> None:
        """记下被挤掉（溢出丢弃）的任务数，计入当前分钟。"""
        if count > 0:
            self._ledger.note_dropped(self._clock.to_wall_ms(self._clock.now_ms()), count)

    def drain_minutes(self) -> tuple[BudgetMinute, ...]:
        """取走已经走完、还没取过的分钟记账，升序；运行时每轮落库一次。没花过权重的分钟也输出。"""
        return self._ledger.drain(self._clock.to_wall_ms(self._clock.now_ms()))

    def _new_bucket(self) -> TokenBucket:
        return TokenBucket(
            self._rules.rate_per_s,
            self._rules.burst,
            monotonic=lambda: self._pace.effective_ms(self._clock.now_ms()) / _MS,
            sleep=self._sleep_effective,
        )

    async def _rebuild_bucket(self) -> None:
        """429 之后换一个新桶：新桶是满的，先取走多出来的部分，使余额与镜像一致。"""
        self._bucket = self._new_bucket()
        surplus = self._rules.burst - self._refilled_level(self._clock.now_ms())
        if surplus > 0:
            await self._bucket.acquire(surplus)
        self._bucket_outdated = False

    async def _sleep_effective(self, seconds: float) -> None:
        """睡到有效时间过去 `seconds` 为止；中途遇到 429 会相应延长。"""
        target = self._pace.effective_ms(self._clock.now_ms()) + seconds * _MS
        while (left_ms := self._pace.reached_at_ms(target) - self._clock.now_ms()) > 0:
            await self._sleep(left_ms / _MS)

    async def _wait_pause(self) -> None:
        while (left_ms := self._pace.pause_until_ms - self._clock.now_ms()) > 0:
            await self._sleep(left_ms / _MS)

    async def _wait_turn(self, cost: int) -> None:
        """画像只用自己的配额与别人用不完的额度（规格 5.6）。

        调度器派发时只认得首页的基础权重；附加权重与后面几页要拿到响应才知道，成交多的地址能到 800，
        不在这里节流就会把热层与成交刷新挤停。桶里过半是富余，直接放行；否则按配额的均速放行。
        """
        self._waiting_turn += cost
        try:
            while not self._has_slack(cost):
                now = self._clock.now_ms()
                left_ms = self._pacer.wait_ms(now)
                if left_ms <= 0:
                    self._pacer.charge(now, cost, self._pace.factor_at(now))
                    return
                await self._sleep(min(left_ms / _MS, _SLACK_CHECK_S))
        finally:
            self._waiting_turn -= cost

    def _has_slack(self, cost: int) -> bool:
        return self._free(self._clock.now_ms()) >= max(cost, self._rules.burst / 2)

    def _free(self, now_ms: int) -> float:
        """桶里没人要的额度。"""
        claimed = sum(self._queued.values()) - self._waiting_turn
        return max(0.0, self._refilled_level(now_ms) - claimed)

    def _refilled_level(self, now_ms: int) -> float:
        elapsed_s = (self._pace.effective_ms(now_ms) - self._level_at_ms) / _MS
        return min(float(self._rules.burst), self._level + elapsed_s * self._rules.rate_per_s)

    def _grant(self, cost: int, category: BudgetCategory, asked_ms: int) -> None:
        now = self._clock.now_ms()
        self._level = max(0.0, self._refilled_level(now) - cost)
        self._level_at_ms = self._pace.effective_ms(now)
        used = self._ledger.spend(now, self._clock.to_wall_ms(now), cost, category)
        _log.debug(
            "hl_budget_granted",
            category=category, cost=cost, waited_ms=now - asked_ms, used_60s=used,
        )  # fmt: skip

    def _until(self, now_ms: int, until_ms: int) -> int | None:
        return self._clock.to_wall_ms(until_ms) if now_ms < until_ms else None
