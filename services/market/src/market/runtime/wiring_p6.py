"""P6 的几个后台任务：Coinbase 成交回补、OKX 小时主动买卖量、原始快照归档。常驻模式才有。

三样都是锦上添花：缺了相应字段为 null，坏了只记日志，谁也不许挡住采集、计算与发布。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection, Coroutine
from dataclasses import dataclass
from typing import Any

from common.clock import Clock
from market.config import Settings
from market.domain import SourceHealth
from market.rules import MarketRules
from market.runtime.raw_archive import RawArchiver, build_raw_archiver
from market.runtime.sources import Sources
from market.runtime.taker_hours import TakerHourFiller, build_taker_hour_filler
from market.runtime.trade_fill import TradeFiller, build_trade_filler
from market.runtime.tuning import Tuning
from market.storage.repo import MarketRepo

__all__ = ["P6Jobs", "build_p6_jobs"]


@dataclass(frozen=True, slots=True)
class P6Jobs:
    """装配好的后台任务；配置关掉的、没有对应数据源的为 None。"""

    trades: TradeFiller | None
    taker_hours: TakerHourFiller | None
    archiver: RawArchiver | None

    def loops(self, stop: asyncio.Event) -> tuple[tuple[str, Coroutine[Any, Any, None]], ...]:
        """要常驻的循环：任务名 → 协程，都在 `stop` 置位后自己结束。"""
        found: list[tuple[str, Coroutine[Any, Any, None]]] = []
        if self.trades is not None:
            found.append(("trade_fill", self.trades.run(stop)))
        if self.taker_hours is not None:
            found.append(("taker_hours", self.taker_hours.run(stop)))
        return tuple(found)

    def health(self) -> tuple[SourceHealth, ...]:
        return () if self.trades is None else self.trades.health()

    def after_cycle(self, now_ms: int, computed: Collection[str]) -> None:
        if self.archiver is not None:
            self.archiver.after_cycle(now_ms, computed)

    async def aclose(self) -> None:
        if self.archiver is not None:
            await self.archiver.aclose()


def build_p6_jobs(
    settings: Settings,
    rules: MarketRules,
    sources: Sources,
    store: MarketRepo,
    clock: Clock,
    tuning: Tuning,
    *,
    retention_ms: int | None,
    ready: Callable[[], bool],
) -> P6Jobs:
    """按配置装配。

    Args:
        retention_ms: 行情库实际生效的保留期。
        ready: 1m K 线的首遍回补做完没有；成交回补要拿 K 线核对，等它做完再开始。
    """
    return P6Jobs(
        build_trade_filler(settings, sources, store, clock, retention_ms, ready=ready),
        build_taker_hour_filler(sources, store, settings.symbol, clock),
        build_raw_archiver(settings, store, rules, tuning),
    )
