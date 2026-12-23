"""Hyperliquid 的假实现：不限速的预算、info、排行榜、WS。"""

from __future__ import annotations

from collections import Counter
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from chain.domain import (
    BUDGET_CATEGORIES,
    SRC_HL_INFO,
    SRC_HL_LEADERBOARD,
    SRC_HL_WS,
    BudgetUsage,
    HlAccountState,
    HlCtx,
    HlFill,
    HlLeaderRow,
    HlTrade,
    LeaderboardResult,
    SourceHealth,
    StreamGap,
)
from chain.testing._base import FakeSource, replay_then_wait
from chain.testing.clock import ManualClock
from chain.testing.factories import make_ctx

__all__ = ["FakeBudget", "FakeHlInfo", "FakeHlStream", "FakeLeaderboard"]

_MAX_STREAM_ADDRESSES: Final = 10


@dataclass(slots=True)
class FakeBudget:
    """不限速的 `HlBudget`：立即放行，只记账；用来断言「每次请求先过预算」。

    Attributes:
        spent: 按顺序记下的 `(权重, 类别)`。
        rate_limited: `note_rate_limited` 被调了几次。
    """

    clock: ManualClock
    spent: list[tuple[int, str]] = field(default_factory=list)
    rate_limited: int = 0

    async def acquire(self, cost: int, category: str) -> None:
        """立即放行；参数非法时与真实现一样报错。"""
        if cost < 1 or category not in BUDGET_CATEGORIES:
            raise ValueError(f"预算参数非法: cost={cost}, category={category}")
        self.spent.append((cost, category))

    def note_rate_limited(self) -> None:
        """只计数。"""
        self.rate_limited += 1

    def usage(self) -> BudgetUsage:
        """把全部花费都当成近 60 秒内的。"""
        by_category: Counter[str] = Counter()
        for cost, category in self.spent:
            by_category[category] += cost
        return BudgetUsage(
            ts_ms=self.clock.now_ms(),
            used_60s=sum(cost for cost, _ in self.spent),
            by_category=dict(by_category),
            rate_per_s=1e9,
            capacity=1e9,
            paused_until_ms=None,
            half_speed_until_ms=None,
            n_429_24h=self.rate_limited,
        )


@dataclass(slots=True)
class FakeHlInfo:
    """`HlInfoSource`：账户与成交明细都来自内存，且像真实现一样先过预算。

    Attributes:
        accounts: 地址 → 当前账户状态；没有登记的地址返回空仓位。
        fills_by_address: 地址 → 成交明细。
        fail_addresses: 查询这些地址时抛 `CollectorError`。
    """

    clock: ManualClock
    budget: FakeBudget
    accounts: dict[str, HlAccountState] = field(default_factory=dict)
    fills_by_address: dict[str, tuple[HlFill, ...]] = field(default_factory=dict)
    fail_addresses: set[str] = field(default_factory=set)
    ctx_value: HlCtx | None = None
    base: FakeSource = field(init=False)

    def __post_init__(self) -> None:
        self.base = FakeSource(SRC_HL_INFO, self.clock)

    async def _enter(self, name: str, address: str, cost: int, category: str) -> None:
        await self.budget.acquire(cost, category)
        if address in self.fail_addresses:
            self.base.fail.add(name)
        try:
            await self.base._enter(name, address, category)
        finally:
            if address in self.fail_addresses:
                self.base.fail.discard(name)

    async def fetch_account(self, address: str, *, category: str) -> HlAccountState:
        """登记过的账户原样返回（时刻换成现在），没登记的返回空账户。"""
        await self._enter("fetch_account", address, 2, category)
        found = self.accounts.get(address)
        if found is None:
            return HlAccountState(address, self.clock.now_ms(), 0.0, 0.0, 0.0, 0.0, (), 0)
        return found

    async def fetch_fills(
        self, address: str, start_ms: int, end_ms: int, *, category: str
    ) -> list[HlFill]:
        """窗口内的成交明细，升序。"""
        await self._enter("fetch_fills", address, 20, category)
        rows = [f for f in self.fills_by_address.get(address, ()) if start_ms <= f.ts_ms < end_ms]
        return sorted(rows, key=lambda f: (f.ts_ms, f.tid))

    async def fetch_ctx(self, symbol: str) -> HlCtx:
        """`ctx_value`，没设则用默认样例。"""
        await self._enter("fetch_ctx", "", 20, "cold")
        return self.ctx_value or make_ctx(ts_ms=self.clock.now_ms())

    def health(self) -> SourceHealth:
        """见 `FakeSource.health`。"""
        return self.base.health()

    async def aclose(self) -> None:
        """可重复调用。"""
        await self.base.aclose()


@dataclass(slots=True)
class FakeLeaderboard:
    """`HlLeaderboardSource`：校验值没变就返回「未变化」。"""

    clock: ManualClock
    rows: tuple[HlLeaderRow, ...] = ()
    validator: str = "v1"
    base: FakeSource = field(init=False)

    def __post_init__(self) -> None:
        self.base = FakeSource(SRC_HL_LEADERBOARD, self.clock)

    async def fetch(self, validator: str | None) -> LeaderboardResult:
        """`validator` 等于当前值时 `not_modified=True`。"""
        await self.base._enter("fetch", validator)
        if validator == self.validator:
            return LeaderboardResult((), self.validator, not_modified=True)
        return LeaderboardResult(self.rows, self.validator, not_modified=False)

    def health(self) -> SourceHealth:
        """见 `FakeSource.health`。"""
        return self.base.health()

    async def aclose(self) -> None:
        """可重复调用。"""
        await self.base.aclose()


@dataclass(slots=True)
class FakeHlStream:
    """`HlStream`：依次放完给定的报文后一直等待，直到被取消。

    Attributes:
        trade_items: 成交与缺口，按给定顺序产出。
        ctx_items: 标的上下文。
        account_items: 地址 → 用户级订阅推来的状态。
    """

    clock: ManualClock
    trade_items: Sequence[HlTrade | StreamGap] = ()
    ctx_items: Sequence[HlCtx] = ()
    account_items: Mapping[str, Sequence[HlAccountState]] = field(default_factory=dict)
    base: FakeSource = field(init=False)

    def __post_init__(self) -> None:
        self.base = FakeSource(SRC_HL_WS, self.clock)

    def trades(self, symbol: str) -> AsyncIterator[HlTrade | StreamGap]:
        """依次产出 `trade_items`。"""
        self.base.calls.append(("trades", symbol))
        return replay_then_wait(self.trade_items)

    def ctx(self, symbol: str) -> AsyncIterator[HlCtx]:
        """依次产出 `ctx_items`。"""
        self.base.calls.append(("ctx", symbol))
        return replay_then_wait(self.ctx_items)

    def accounts(self, addresses: Sequence[str]) -> AsyncIterator[HlAccountState]:
        """依次产出这些地址的状态。

        Raises:
            ValueError: 超过 10 个地址。
        """
        if len(addresses) > _MAX_STREAM_ADDRESSES:
            raise ValueError(f"用户级订阅至多 {_MAX_STREAM_ADDRESSES} 个地址: {len(addresses)}")
        self.base.calls.append(("accounts", tuple(addresses)))
        items = [state for address in addresses for state in self.account_items.get(address, ())]
        return replay_then_wait(items)

    def health(self) -> SourceHealth:
        """见 `FakeSource.health`。"""
        return self.base.health()

    async def aclose(self) -> None:
        """可重复调用。"""
        await self.base.aclose()
