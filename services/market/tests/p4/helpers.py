"""P4 接线测试共用的常量与造数据小工具。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field

from market.domain import Bar1m, MarketKind, Venue
from market.p4.api import NOTHING, CycleCtx, JobResult, P4Deps
from netkit import SourceHealth
from quant.series import Point

MIN = 60_000
HOUR = 60 * MIN
DAY = 24 * HOUR
T0 = 1_797_552_000_000  # 2026-12-18 00:00 UTC：同时是 1H / 4H / 1D 边界
SYMBOL = "BTC"


def point(ts_ms: int, value: float, *, lag_ms: int = 0) -> Point:
    return Point(ts_ms, ts_ms + lag_ms, value, None)


def bar(
    open_ms: int, close: float, *, venue: Venue = "binance", market: MarketKind = "perp",
    symbol: str = SYMBOL, vol: float = 2.0, buy: float | None = 1.25,
) -> Bar1m:  # fmt: skip
    """一根 1m 条：高低各离收盘 1 美元。"""
    sell = None if buy is None else vol - buy
    return Bar1m(venue, market, symbol, open_ms, close, close + 1, close - 1, close, vol, buy, sell)


def bars(start_ms: int, minutes: int, base: float = 100_000.0, **kwargs: object) -> list[Bar1m]:
    """从 `start_ms` 起连续 `minutes` 根，收盘价逐分钟 +1。"""
    return [bar(start_ms + i * MIN, base + i, **kwargs) for i in range(minutes)]  # type: ignore[arg-type]


@dataclass
class FakeSource:
    """一个 P4 采集源：`error` 不为 None 时抛它；`gate` 不为 None 时先等它放行。"""

    name: str
    interval_s: int = 300
    error: Exception | None = None
    gate: asyncio.Event | None = None
    close_error: Exception | None = None
    health_error: Exception | None = None
    calls: list[int] = field(default_factory=list)
    finished: list[int] = field(default_factory=list)
    closed: int = 0

    async def collect(self, now_ms: int) -> int:
        self.calls.append(now_ms)
        if self.gate is not None:
            await self.gate.wait()
        if self.error is not None:
            raise self.error
        self.finished.append(now_ms)
        return 1

    def health(self) -> tuple[SourceHealth, ...]:
        if self.health_error is not None:
            raise self.health_error
        return (SourceHealth(self.name, self.error is None, None, None, None),)

    async def aclose(self) -> None:
        self.closed += 1
        if self.close_error is not None:
            raise self.close_error


@dataclass
class FakeJob:
    """一个 P4 任务：返回 `result`（可调用时按上下文现算）；`due_error` / `run_error` 时抛它。"""

    name: str
    result: JobResult | Callable[[CycleCtx, P4Deps], JobResult] = NOTHING
    is_due: bool = True
    due_error: Exception | None = None
    run_error: Exception | None = None
    seen: list[CycleCtx] = field(default_factory=list)

    def due(self, now_ms: int) -> bool:
        if self.due_error is not None:
            raise self.due_error
        return self.is_due

    def run(self, ctx: CycleCtx, deps: P4Deps) -> JobResult:
        self.seen.append(ctx)
        if self.run_error is not None:
            raise self.run_error
        return self.result(ctx, deps) if callable(self.result) else self.result
