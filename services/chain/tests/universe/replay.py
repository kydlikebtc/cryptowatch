"""合成任务流：一个会成交、会换仓、会冒出新面孔的假市场，驱动调度内核与真的 `WeightBudget`。

不用事件循环：每一拍（1 秒）喂成交 → 取任务 → 逐个过预算 → 交回结果，时钟只在预算等待与拍尾前进。
记账用独立的流水（`grants`），不看被测代码自己的统计。
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from random import Random

from chain.domain import HlAccountState, HlTrade
from chain.rules import HlUniverseRules
from chain.testing import (
    BASE_PRICE,
    default_rules,
    make_account,
    make_leader_row,
    make_position,
    synthetic_address,
)
from chain.universe import Task, WeightBudget, select_census
from chain.universe.core import UniverseCore

from .sim import Grant, SimTime

__all__ = ["Replay", "World", "scaled_rules"]

_STRANGERS = 50_000  # 陌生地址的编号起点


def scaled_rules(factor: int) -> HlUniverseRules:
    """同比缩小的规则：每次请求贵 `factor` 倍、地址与次数少 `factor` 倍，各项权重 / 分不变。

    24 小时回放用它省时间；预算、配额、优先级、间隔与暂停都是默认规则文件的原值。
    """
    rules = default_rules().universe
    budget, tiers = rules.budget, rules.tiers
    weights = budget.weights.model_copy(update={"account": budget.weights.account * factor})
    return rules.model_copy(
        update={
            "budget": budget.model_copy(update={"weights": weights}),
            "event": rules.event.model_copy(
                update={"max_per_min": rules.event.max_per_min // factor}
            ),
            "probe": rules.probe.model_copy(
                update={"max_per_min": rules.probe.max_per_min // factor}
            ),
            "tiers": tiers.model_copy(
                update={"hot_n": tiers.hot_n // factor, "warm_n": tiers.warm_n // factor}
            ),
        }
    )


@dataclass(slots=True)
class World:
    """假市场的真实状态：编号 → 名义额（美元，带符号）。

    持仓者的仓位围着各自的目标上下波动；陌生人多数只做日内，成交额不大时当即平掉。
    """

    sizes_usd: dict[int, float]
    holders: int
    index_of: dict[str, int] = field(default_factory=dict)

    @classmethod
    def create(cls, holders: int, idle: int) -> World:
        """`holders` 个持仓者的名义额按幂律从 5,000 万降到 5 万，另有 `idle` 个没仓位的榜单地址。"""
        slope = math.log(1000) / math.log(holders)
        sizes = {i: (1 if i % 2 else -1) * 5.5e7 / (i + 1) ** slope for i in range(holders)}
        sizes.update(dict.fromkeys(range(holders, holders + idle), 0.0))
        world = cls(sizes, holders)
        world.index_of = {synthetic_address(i): i for i in sizes}
        return world

    def account(self, address: str, ts_ms: int) -> HlAccountState:
        index = self.index_of[address]
        size = self.sizes_usd.get(index, 0.0) / BASE_PRICE
        position = make_position(index, size, ts_ms=ts_ms) if abs(size) > 1e-9 else None
        return make_account(index, position, ts_ms=ts_ms)

    def trade(self, tid: int, buyer: int, seller: int, usd: float, ts_ms: int) -> HlTrade:
        for index, sign in ((buyer, 1), (seller, -1)):
            self.index_of.setdefault(synthetic_address(index), index)
            size = self.sizes_usd.get(index, 0.0)
            if index < self.holders:
                usd_after = size + sign * min(usd, abs(size) / 10)
            else:
                usd_after = sign * usd if usd > 200_000 else 0.0
            self.sizes_usd[index] = usd_after
        return HlTrade(
            "BTC", ts_ms, BASE_PRICE, usd / BASE_PRICE, "buy",
            synthetic_address(buyer), synthetic_address(seller), tid, "0x0",
        )  # fmt: skip


@dataclass(slots=True)
class Replay:
    """一次回放。

    Attributes:
        grants: (放行时刻, 权重, 类别) 的完整流水。
        polls: 地址 → 每次成功轮询的 (时刻, 类别)。
        profiled: 做过画像的 (时刻, 地址)。
        limit_at: 这些时刻之后的第一个请求收到 429。
        limited: 实际收到 429 的时刻。
        age_p95: 层 → 每分钟抽查一次的 (时刻, 距上次成功轮询的时长 ÷ 新鲜度时限 的 P95)，
            从 `watch_from_ms` 起。
        trades_per_s: 时刻 → 该秒的平均成交笔数。
    """

    world: World
    limit_at: list[int] = field(default_factory=list)
    trades_per_s: Callable[[int], float] = lambda _: 1.0
    profile_extra: int = 3
    rules: HlUniverseRules = field(default_factory=lambda: default_rules().universe)
    seed: int = 7
    tick_ms: int = 1_000
    watch_from_ms: int = 0
    time: SimTime = field(default_factory=SimTime)
    grants: list[Grant] = field(default_factory=list)
    polls: dict[str, list[tuple[int, str]]] = field(default_factory=lambda: defaultdict(list))
    profiled: list[tuple[int, str]] = field(default_factory=list)
    log: list[tuple[int, str, str]] = field(default_factory=list)
    limited: list[int] = field(default_factory=list)
    age_p95: dict[str, list[tuple[int, float]]] = field(default_factory=lambda: defaultdict(list))
    core: UniverseCore = field(init=False)
    budget: WeightBudget = field(init=False)
    _random: Random = field(init=False)
    _tid: int = 0

    def __post_init__(self) -> None:
        self._random = Random(self.seed)  # noqa: S311
        self.core = UniverseCore("BTC", self.rules, default_rules().profiles)
        self.budget = WeightBudget(self.rules.budget, self.time.clock, sleep=self.time.sleep)

    def start_from_leaderboard(self) -> None:
        """冷启动：全部榜单地址排队普查，按近月成交额（这里与名义额同序）。"""
        rows = [
            make_leader_row(i, month_vlm=1e9 / (i + 1)) for i in self.world.sizes_usd if i % 6 != 5
        ]  # 六个里有一个不在榜，只能靠成交流发现
        census = select_census(rows, self.time.now_ms, self.rules)
        self.core.merge_leaderboard(rows, census)

    async def run(self, duration_ms: int) -> None:
        """跑 `duration_ms` 毫秒的假时间。"""
        end_ms = self.time.now_ms + duration_ms
        next_retier = self.time.now_ms + self.rules.tiers.retier_s * 1000
        while self.time.now_ms < end_ms:
            tick_ms = self.time.now_ms
            if tick_ms >= next_retier:
                self.core.retier(tick_ms)
                next_retier += self.rules.tiers.retier_s * 1000
            self._feed_trades(tick_ms)
            self.budget.note_dropped(self.core.collect_events(tick_ms))
            for task in self.core.next_tasks(tick_ms, self.budget.state(), room=500):
                await self._execute(task)
            if self.watch_from_ms and tick_ms >= self.watch_from_ms:
                self._watch_ages(tick_ms)
                self.watch_from_ms += 60_000  # 固定时刻表：某一拍拖长了也不漂移
            self.time.clock.advance(max(0, tick_ms + self.tick_ms - self.time.now_ms))

    def _watch_ages(self, now_ms: int) -> None:
        ages: dict[str, list[float]] = defaultdict(list)
        for row in self.core.registry:
            limit_s = self.rules.freshness_s.limit_s(row.tier)
            if limit_s is not None and row.last_ok_ms is not None:
                ages[row.tier].append((now_ms - row.last_ok_ms) / (limit_s * 1000))
        for tier, values in ages.items():
            values.sort()
            self.age_p95[tier].append((now_ms, values[int(len(values) * 0.95)]))

    async def _execute(self, task: Task) -> None:
        self.log.append((self.time.now_ms, task.category, task.address))
        await self._acquire(task.cost, task.category)
        now = self.time.now_ms
        if self.limit_at and now >= self.limit_at[0]:
            self.limit_at.pop(0)
            self.limited.append(now)
            self.budget.note_rate_limited()
            if task.kind == "account":
                self.core.fail(task, now)
            else:
                self.core.profiled(task.address)
            return
        if task.kind == "fills":
            if self.profile_extra:
                await self._acquire(self.profile_extra, task.category)
            self.profiled.append((self.time.now_ms, task.address))
            self.core.profiled(task.address)
            return
        self.core.complete(task, self.world.account(task.address, now), now)
        self.polls[task.address].append((now, task.category))

    async def _acquire(self, cost: int, category: str) -> None:
        await self.budget.acquire(cost, category)
        self.grants.append((self.time.now_ms, cost, category))

    def _feed_trades(self, now_ms: int) -> None:
        random = self._random
        mean = self.trades_per_s(now_ms) * self.tick_ms / 1000
        count = math.floor(mean) + (random.random() < mean % 1)
        for _ in range(count):
            self._tid += 1
            buyer, seller = self._party(), self._party()
            usd = min(3e6, 2_000 * random.paretovariate(1.1))
            self.core.note_trade(self.world.trade(self._tid, buyer, seller, usd, now_ms), now_ms)

    def _party(self) -> int:
        random = self._random
        if random.random() < 0.55:
            return int(self.world.holders * random.random() ** 2)  # 偏向大户
        return _STRANGERS + random.randrange(4_000)
