"""运行器测试用的假外部：可编排的 WS、像真客户端一样先过预算的 info、记录回调的下游。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from chain.domain import (
    SRC_HL_INFO,
    HlAccountState,
    HlAddress,
    HlCtx,
    HlFill,
    HlLeaderRow,
    HlTrade,
    LeaderboardResult,
    SourceHealth,
    StreamGap,
)
from chain.rules import HlUniverseRules
from chain.testing import (
    FakeLeaderboard,
    ManualClock,
    MemoryChainStore,
    default_rules,
    make_account,
    make_ctx,
    make_position,
    synthetic_address,
)
from chain.universe import AccountObservation, UniverseRunner, WeightBudget
from netkit import CollectorError, RateLimitedError

from .virtual import LoopClock

__all__ = ["Board", "Desk", "Info", "Sink", "Stream"]


@dataclass(slots=True)
class Board(FakeLeaderboard):
    """`HlLeaderboardSource`：另外记下每次取的时候循环走到第几秒。

    Attributes:
        down_s: 循环时间在这个区间（含头不含尾）里开始取的一律取不到。
        took_s: 取一次要多久，成败都一样。
    """

    at_s: list[float] = field(default_factory=list)
    down_s: tuple[float, float] = (0, 0)
    took_s: float = 0

    async def fetch(self, validator: str | None) -> LeaderboardResult:
        now_s = asyncio.get_running_loop().time()
        self.at_s.append(now_s)
        if self.took_s:
            await asyncio.sleep(self.took_s)
        if self.down_s[0] <= now_s < self.down_s[1]:
            raise CollectorError("网络不通")
        # 不用无参 super()：带 slots 的 dataclass 会重新生成类，那种写法找不到父类。
        return await FakeLeaderboard.fetch(self, validator)


@dataclass(slots=True)
class Info:
    """`HlInfoSource`：仓位来自 `sizes`（地址 → 带符号数量），请求耗时 0.4 秒。

    Attributes:
        sent: 真正发出去的请求 (时刻, 类别, 地址)。
        failing: 查这些地址一律失败。
        crash: 查这些地址抛非预期异常。
        limit_after_ms: 到了这些时刻，下一个请求收到 429。
        down: True 时全部失败。
    """

    budget: WeightBudget
    clock: LoopClock
    sizes: dict[str, float]
    sent: list[tuple[int, str, str]] = field(default_factory=list)
    failing: set[str] = field(default_factory=set)
    crash: set[str] = field(default_factory=set)
    limit_after_ms: list[int] = field(default_factory=list)
    down: bool = False
    ctx_calls: int = 0

    async def fetch_account(self, address: str, *, category: str) -> HlAccountState:
        await self.budget.acquire(2, category)
        self.sent.append((self.clock.now_ms(), category, address))
        await asyncio.sleep(0.4)
        now = self.clock.now_ms()
        if self.limit_after_ms and now >= self.limit_after_ms[0]:
            self.limit_after_ms.pop(0)
            self.budget.note_rate_limited()
            raise RateLimitedError(
                "429", path="/info", attempts=1, status=429, retry_after_s=None
            )  # fmt: skip
        if address in self.crash:
            raise ZeroDivisionError("解析器写错了")
        if self.down or address in self.failing:
            raise CollectorError("失败")
        size = self.sizes.get(address, 0.0)
        position = make_position(0, size, ts_ms=now) if size else None
        account = make_account(0, position, ts_ms=now)
        return _renamed(account, address)

    async def fetch_fills(self, *_: Any, **__: Any) -> list[HlFill]:
        raise AssertionError("运行器不直接取成交明细")

    async def fetch_ctx(self, symbol: str) -> HlCtx:
        await self.budget.acquire(20, "cold")
        self.ctx_calls += 1
        if self.down:
            raise CollectorError("失败")
        return make_ctx(ts_ms=self.clock.now_ms())

    def health(self) -> SourceHealth:
        return SourceHealth(SRC_HL_INFO, True, self.clock.now_ms(), 1, None)

    async def aclose(self) -> None: ...


def _renamed(account: HlAccountState, address: str) -> HlAccountState:
    positions = tuple(replace(p, address=address) for p in account.positions)
    return replace(account, address=address, positions=positions)


@dataclass(slots=True)
class Stream:
    """`HlStream`：三个频道各一条队列；放进去异常就由迭代抛出。"""

    trade_queue: asyncio.Queue[Any] = field(default_factory=asyncio.Queue)
    ctx_queue: asyncio.Queue[Any] = field(default_factory=asyncio.Queue)
    account_queue: asyncio.Queue[Any] = field(default_factory=asyncio.Queue)
    subscribed: list[tuple[str, ...]] = field(default_factory=list)

    def trades(self, symbol: str) -> AsyncIterator[HlTrade | StreamGap]:
        return _drain(self.trade_queue)

    def ctx(self, symbol: str) -> AsyncIterator[HlCtx]:
        return _drain(self.ctx_queue)

    def accounts(self, addresses: Sequence[str]) -> AsyncIterator[HlAccountState]:
        self.subscribed.append(tuple(addresses))
        return _drain(self.account_queue)

    def health(self) -> SourceHealth:
        raise NotImplementedError

    async def aclose(self) -> None: ...


async def _drain(queue: asyncio.Queue[Any]) -> AsyncIterator[Any]:
    while True:
        item = await queue.get()
        if isinstance(item, Exception):
            raise item
        yield item


@dataclass(slots=True)
class Sink:
    """记录回调；`broken` 里的回调名会抛异常。"""

    events: list[tuple[str, Any]] = field(default_factory=list)
    broken: set[str] = field(default_factory=set)
    slow_s: float = 0.0

    async def _note(self, name: str, item: Any) -> None:
        if self.slow_s:
            await asyncio.sleep(self.slow_s)
        self.events.append((name, item))
        if name in self.broken:
            raise RuntimeError(f"{name} 坏了")

    async def on_account(self, observation: AccountObservation) -> None:
        await self._note("on_account", observation)

    async def on_trade(self, trade: HlTrade, sizes: Mapping[str, float]) -> None:
        await self._note("on_trade", (trade.tid, dict(sizes)))

    async def on_gap(self, gap: StreamGap) -> None:
        await self._note("on_gap", gap)

    async def refresh_profile(self, address: str) -> None:
        await self._note("refresh_profile", address)

    def of(self, name: str) -> list[Any]:
        return [item for kind, item in self.events if kind == name]


class Desk:
    """把一套假外部与运行器接好；必须在事件循环里构造。"""

    def __init__(
        self,
        *,
        rules: HlUniverseRules | None = None,
        sizes: dict[int, float] | None = None,
        rows: Sequence[HlAddress] = (),
        board: Sequence[HlLeaderRow] = (),
        store: MemoryChainStore | None = None,
    ) -> None:
        bundle = default_rules()
        self.clock = LoopClock()
        self.rules = rules or bundle.universe
        self.store = store or MemoryChainStore()
        self.store.upsert_addresses(rows)
        self.budget = WeightBudget(self.rules.budget, self.clock)
        by_address = {synthetic_address(i): size for i, size in (sizes or {}).items()}
        self.info = Info(self.budget, self.clock, by_address)
        self.stream = Stream()
        self.board = Board(ManualClock(self.clock.now_ms()), tuple(board))
        self.sink = Sink()
        self.runner = UniverseRunner(
            symbol="BTC", info=self.info, stream=self.stream, leaderboard=self.board,
            store=self.store, budget=self.budget, rules=self.rules,
            profile_rules=bundle.profiles, clock=self.clock, sink=self.sink,
        )  # fmt: skip

    async def run_for(self, seconds: float) -> None:
        """常驻运行这么久后取消；取消必须干净退出。"""
        task = asyncio.create_task(self.runner.run())
        await asyncio.sleep(seconds)
        assert not task.done()
        task.cancel()
        assert isinstance((await asyncio.gather(task, return_exceptions=True))[0], BaseException)
