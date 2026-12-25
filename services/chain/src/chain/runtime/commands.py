"""各子命令要的数据源与库在这里打开、用完关掉；命令本身的逻辑在 `serve` / `replay` / `tools`。"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Final

from chain.collectors import cex as cex_sources
from chain.config import Settings
from chain.domain import HlTrade, StreamGap
from chain.marketdb import open_market_reader
from chain.ports import ChainStore
from chain.rules import ChainRules, load_chain_rules
from chain.runtime import tools
from chain.runtime.parts import Sources
from chain.runtime.replay import replay as run_replay
from chain.runtime.sentinel_report import ReplayPlan, sentinel_replay
from chain.runtime.serve import install_stop_handlers, serve
from chain.runtime.tools import Report
from chain.runtime.tuning import Tuning
from chain.runtime.wiring import (
    build_hl_sources,
    build_http_client,
    build_publisher,
    close_sources,
)
from chain.storage import open_store, open_store_for_reading
from chain.universe import AccountObservation
from common.clock import Clock

__all__ = ["replay", "run_tool", "serve"]

# 只查不写的命令：库文件写不进时照样可用。`liq-calibrate` 要把结果存进库，不在其中。
_READ_ONLY_COMMANDS: Final = frozenset({"budget-report", "cex-replay"})


class _IdleSink:
    """`seed-import` 只登记地址、不轮询，回调不会被用到。"""

    async def on_account(self, observation: AccountObservation) -> None: ...

    async def on_trade(self, trade: HlTrade, sizes: Mapping[str, float]) -> None: ...

    async def on_gap(self, gap: StreamGap) -> None: ...

    async def refresh_profile(self, address: str) -> None: ...


async def replay(
    settings: Settings, fixtures_dir: Path, clock: Clock, *, age_s: int, keep_times: bool
) -> bool:
    """`replay` 命令；全部发布成功返回 True。"""
    async with build_http_client(settings) as client:
        publisher = build_publisher(settings, client, clock)
        return await run_replay(fixtures_dir, publisher, clock, age_s=age_s, keep_times=keep_times)


@asynccontextmanager
async def _store(settings: Settings, command: str) -> AsyncIterator[ChainStore]:
    opener = open_store_for_reading if command in _READ_ONLY_COMMANDS else open_store
    store = await asyncio.to_thread(opener, settings.db_url)
    try:
        yield store
    finally:
        await asyncio.to_thread(store.close)


async def run_tool(args: argparse.Namespace, settings: Settings, clock: Clock) -> Report:
    """执行一个出报告的命令。

    Raises:
        ConfigError: 配置或规则文件不允许这个命令。
        RuleFileError: `sentinel-replay --rules` 的文件不合格。
        SeedError, ToolError, StorageError, MarketDbError: 见 `chain.runtime.tools` 各函数。
    """
    rules = load_chain_rules(settings.rules_dir)
    if args.command == "smoke":
        return await tools.smoke(settings, rules, clock)
    if args.command == "sentinel-replay":  # 只读两份副本，不打开线上库
        plan = ReplayPlan(args.archive, args.chain_db, args.start_ms, args.end_ms, args.rules)
        return await asyncio.to_thread(sentinel_replay, plan, settings, rules, Tuning())
    async with _store(settings, args.command) as store:
        if args.command == "backfill":
            return await _backfill(settings, rules, store, clock)
        if args.command == "seed-import":
            return await _import_seeds(args.file, settings, rules, store, clock)
        return await asyncio.to_thread(_read_history, args, settings, rules, store, clock)


async def _backfill(
    settings: Settings, rules: ChainRules, store: ChainStore, clock: Clock
) -> Report:
    stop = asyncio.Event()
    install_stop_handlers(stop)
    collectors = cex_sources.build_cex_collectors(settings, rules.cex, clock)
    try:
        return await tools.backfill(collectors, store, settings.symbol, clock, stop)
    finally:
        await asyncio.gather(*(item.aclose() for item in collectors), return_exceptions=True)


async def _import_seeds(
    path: Path, settings: Settings, rules: ChainRules, store: ChainStore, clock: Clock
) -> Report:
    sources = build_hl_sources(settings, rules, clock)
    try:
        return await tools.import_seeds(
            path, symbol=settings.symbol, sources=sources, sink=_IdleSink(), store=store,
            rules=rules, clock=clock,
        )  # fmt: skip
    finally:
        idle = Sources(sources, (), (), open_market_reader(None, clock))
        await close_sources(idle, step_s=Tuning().close_step_s)


def _read_history(
    args: argparse.Namespace, settings: Settings, rules: ChainRules, store: ChainStore,
    clock: Clock,
) -> Report:  # fmt: skip
    now_ms = clock.now_ms()
    if args.command == "budget-report":
        return tools.budget_report(store, hours=args.hours, now_ms=now_ms, rules=rules)
    market = open_market_reader(settings.market_db_url, clock)
    job = tools.replay_cex if args.command == "cex-replay" else tools.calibrate_liq_est
    try:
        return job(
            market, store, settings.cex_venues, settings.symbol, days=args.days, now_ms=now_ms,
            rules=rules, tuning=Tuning(),
        )  # fmt: skip
    finally:
        market.close()
