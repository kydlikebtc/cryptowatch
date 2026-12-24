"""运行时测试的公共件：假数据源装配出来的整个服务、会记账的假发布器。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from chain.calc.hl import LiqSuspect
from chain.config import Settings
from chain.domain import BigTradeCell, HlLiqEventRow, HlTag, HlTrackedTrade, MktBar1m, TakerSide
from chain.ports import ChainStore
from chain.rules import ChainRules
from chain.rules.outcomes import load_chain_outcome_rules
from chain.runtime.parts import HlSources, Sources
from chain.runtime.tuning import MINUTE_MS, Tuning
from chain.runtime.wiring import App, build_app
from chain.testing import (
    BASE_PRICE,
    NOW_MS,
    FakeBigTradeStream,
    FakeBinance,
    FakeBudget,
    FakeBybit,
    FakeHlInfo,
    FakeHlStream,
    FakeLeaderboard,
    FakeMarketReader,
    FakeOkx,
    ManualClock,
    default_rules,
    make_bars,
    make_ctx,
    make_settings,
    synthetic_address,
)
from chain.universe import UniverseSnapshot, WeightBudget
from contract import BlockEnvelope
from contract.hl_positions import MoveAction

RULES = default_rules()
FAST = Tuning(
    restart_s=0.01, flush_interval_s=0.01, drain_s=2.0, close_step_s=1.0, publish_min_budget_s=1.0,
    notify_close_s=1.0, notify_restart_s=0.01, moves_settle_ms=0,
)  # fmt: skip
VENUES = ("binance", "bybit", "okx")
A = synthetic_address(1)


@dataclass(slots=True)
class FakePublisher:
    """记下每个信封；`fail` 里的块发布失败，`hang` 里的一直挂着。"""

    fail: set[str] = field(default_factory=set)
    hang: set[str] = field(default_factory=set)
    sent: list[BlockEnvelope[Any]] = field(default_factory=list)
    tried: list[str] = field(default_factory=list)

    async def publish(self, envelope: BlockEnvelope[Any]) -> bool:
        self.tried.append(envelope.block)
        if envelope.block in self.hang:
            await asyncio.Event().wait()
        if envelope.block in self.fail:
            return False
        self.sent.append(envelope)
        return True

    def blocks(self) -> list[str]:
        return [envelope.block for envelope in self.sent]

    def last(self, block: str) -> BlockEnvelope[Any]:
        found: BlockEnvelope[Any] = next(e for e in reversed(self.sent) if e.block == block)
        return found


@dataclass(slots=True)
class FakeUniverse:
    """`UniverseLike`：快照由测试直接给。"""

    current: UniverseSnapshot
    queued: tuple[str, ...] = ()
    tags: dict[str, HlTag] = field(default_factory=dict)
    ran_once: int = 0

    async def run(self) -> None:
        await asyncio.Event().wait()

    async def run_once(self, budget_weight: int) -> None:
        self.ran_once = budget_weight

    def snapshot(self) -> UniverseSnapshot:
        return self.current

    def set_profile_queue(self, addresses: Sequence[str]) -> None:
        self.queued = tuple(addresses)

    def apply_tag(self, address: str, tag: HlTag, tag_version: str) -> None:
        self.tags[address] = tag

    async def import_addresses(self, addresses: Sequence[str]) -> int:
        return len(addresses)


def bars(now_ms: int, minutes: int = 180) -> tuple[MktBar1m, ...]:
    """三所永续近 `minutes` 分钟的已收盘条。"""
    start = now_ms - now_ms % MINUTE_MS - minutes * MINUTE_MS
    closes = [97_000.0 + (i % 40) * 5 for i in range(minutes)]
    return tuple(bar for venue in VENUES for bar in make_bars(start, closes, venue=venue))


def make_sources(
    clock: ManualClock,
    *,
    hl: bool = True,
    big: Sequence[BigTradeCell] = (),
    market: FakeMarketReader | None = None,
    rules: ChainRules = RULES,
) -> Sources:
    """全部换成假实现的数据源。"""
    hl_sources = HlSources(
        budget=WeightBudget(rules.universe.budget, clock),
        info=FakeHlInfo(clock, FakeBudget(clock)),
        stream=FakeHlStream(clock, ctx_items=(make_ctx(ts_ms=clock.now_ms()),)),
        leaderboard=FakeLeaderboard(clock),
    )
    return Sources(
        hl=hl_sources if hl else None,
        cex=(FakeBinance(clock), FakeBybit(clock), FakeOkx(clock)),
        big=tuple(
            FakeBigTradeStream(v, clock, tuple(cell for cell in big if cell.venue == v))  # type: ignore[arg-type]
            for v in VENUES
        ),
        market=market or FakeMarketReader(clock, bars=bars(clock.now_ms())),
    )


def make_app(
    clock: ManualClock,
    store: ChainStore,
    publisher: FakePublisher,
    *,
    sources: Sources | None = None,
    settings: Settings | None = None,
    rules: ChainRules = RULES,
    tuning: Tuning = FAST,
    with_notify: bool = False,
    halted: Callable[[], bool] = lambda: False,
) -> App:
    """用真的装配函数接起来，只有数据源、存储与发布是假的。"""
    settings = settings or make_settings(
        market_db_url="sqlite:///unused.db", status_path=None, hl_enabled=True
    )
    return build_app(
        settings, rules, outcome_rules=load_chain_outcome_rules(None), tuning=tuning, clock=clock,
        store=store, publisher=publisher,
        sources=sources or make_sources(clock, hl=settings.hl_enabled), with_notify=with_notify,
        halted=halted,
    )  # fmt: skip


def clock_at(offset_ms: int = 0) -> ManualClock:
    return ManualClock(NOW_MS + offset_ms)


def trade(
    tid: int, size: float, prev: float, *, side: TakerSide = "buy", ts_ms: int = NOW_MS,
    index: int = 1,
) -> HlTrackedTrade:  # fmt: skip
    action: MoveAction = "open" if prev == 0 else "add"
    return HlTrackedTrade(
        tid, synthetic_address(index), "BTC", ts_ms, side, action, size, BASE_PRICE, prev
    )


def suspect(ts_ms: int = NOW_MS) -> LiqSuspect:
    row = HlLiqEventRow(ts_ms, A, "BTC", "long", 30.0, 96_000.0, 2.88e6, "suspected")
    return LiqSuspect(row, ts_ms - 60_000, ts_ms)


async def settle() -> None:
    """让已经就绪的任务跑完。"""
    for _ in range(20):
        await asyncio.sleep(0)
