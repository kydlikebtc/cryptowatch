"""一轮 REST 采集：各采集器并发取数并落库，单个失败不拖垮整轮，整轮有时间预算。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from types import MappingProxyType
from typing import Final

from common.clock import Clock
from common.logging import get_logger
from market.domain import HtfInterval, MarketKind, Venue
from market.ports import (
    BookSource,
    Collector,
    FundingSource,
    Klines1mSource,
    KlinesHtfSource,
    OiSource,
    PriceSource,
    Store,
)
from market.ports_p2 import DvolHistorySource
from market.runtime.sources import Sources
from market.runtime.tuning import DAY_MS, HTF_MS, MINUTE_MS, Tuning, floor_minute

__all__ = ["DVOL_HISTORY", "CollectPlan", "CollectReport", "collect_round"]

_log = get_logger(__name__)
_OVER_BUDGET: Final = "超出本轮采集时间预算，请求被取消"
_Job = Callable[[], Awaitable[None]]
DVOL_HISTORY: Final = "dvol_history"
"""可选作业名：DVOL 日度历史（P2 助推因子的一年分位用）。"""


@dataclass(frozen=True, slots=True)
class CollectPlan:
    """一轮采集的参数。

    Attributes:
        symbol: 标的。
        budget_s: 本轮采集的时间预算，秒。
        book_depth_pct: 订单簿范围。
        htf_limits: 各高周期 K 线要保有的根数。
        with_options / with_macro: 本轮是否到了期权 / 宏观的采集周期。
        stablecoin_days: 稳定币市值拉取天数。
        htf_force: True 时不管库里最新一根是否还新，都把高周期 K 线整段拉一遍（进程首轮用：
            P2 要的日线 / 周线根数比库里已有的多，光等「该有新一根了」补不上早先的历史）。
        dvol_history_days: 本轮顺带拉多少天的 DVOL 日度历史；None 表示不拉。
    """

    symbol: str
    budget_s: float
    book_depth_pct: float
    htf_limits: Mapping[HtfInterval, int]
    with_options: bool
    with_macro: bool
    stablecoin_days: int
    htf_force: bool = False
    dvol_history_days: float | None = None


@dataclass(frozen=True, slots=True)
class CollectReport:
    """一轮采集的结果。

    Attributes:
        jobs: 本轮的作业数。
        errors: 场所 → 本轮失败原因（多条用「; 」连接）。
        venues: 本轮有作业的场所数。
        optional_done: 本轮做成了的可选作业（如 `DVOL_HISTORY`）。可选作业失败只记日志、
            不进 `errors`——它们不是每轮必需的，不该把所属场所标成本轮失败。
    """

    jobs: int
    duration_ms: int
    errors: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    venues: int = 0
    optional_done: frozenset[str] = frozenset()

    @property
    def any_ok(self) -> bool:
        """至少有一个场所本轮没有任何失败（全部数据源都出错才算这一轮采集失败）。"""
        return len(self.errors) < self.venues

    def failed(self, venue: str) -> bool:
        return venue in self.errors


def _dvol_history_source(sources: Sources) -> DvolHistorySource | None:
    """期权采集器若还能给 DVOL 历史就返回它（能力协议，按结构判断）。"""
    source: object = sources.options
    return source if isinstance(source, DvolHistorySource) else None


class _Round:
    """一轮采集的作业清单与错误收集（只活一轮）。"""

    def __init__(
        self, sources: Sources, store: Store, clock: Clock, plan: CollectPlan, tuning: Tuning
    ) -> None:
        self._sources = sources
        self._store = store
        self._clock = clock
        self._plan = plan
        self._tuning = tuning
        self._jobs: list[tuple[str, str, _Job]] = []
        self._errors: dict[str, list[str]] = {}
        self.optional_done: set[str] = set()

    # ------------------------------------------------------------ 作业登记
    def _add(self, venue: str, name: str, job: _Job) -> None:
        self._jobs.append((venue, name, job))

    def plan_jobs(self) -> None:
        for collector in self._sources.rest:
            self._plan_rest(collector)
        if self._sources.hl is not None:
            self._add("hyperliquid", "asset_ctx", self._hl)
        if self._plan.with_options and self._sources.options is not None:
            self._add("deribit", "option_chain", self._chain)
            self._add("deribit", "dvol", self._dvol)
        if self._plan.dvol_history_days is not None and _dvol_history_source(self._sources):
            self._add("deribit", DVOL_HISTORY, self._dvol_history)
        if self._plan.with_macro and self._sources.macro is not None:
            venue = str(self._sources.macro.venue)
            self._add(venue, "stablecoin_caps", self._caps)

    def _plan_rest(self, c: Collector) -> None:
        venue, symbol = c.venue, self._plan.symbol
        if isinstance(c, Klines1mSource):
            for market in sorted(c.kline_markets):
                self._add(venue, f"klines_1m.{market}", partial(self._klines, c, venue, market))
        if isinstance(c, KlinesHtfSource):
            for interval in self._plan.htf_limits:
                self._add(venue, f"klines_{interval}", partial(self._htf, c, venue, interval))
        if isinstance(c, OiSource):
            self._add(venue, "oi", partial(self._oi, c, symbol))
        if isinstance(c, FundingSource):
            self._add(venue, "funding", partial(self._funding, c, symbol))
        if isinstance(c, PriceSource):
            self._add(venue, "prices", partial(self._prices, c, symbol))
        if isinstance(c, BookSource):
            for market in sorted(c.book_markets):
                self._add(venue, f"book.{market}", partial(self._book, c, market))

    # ------------------------------------------------------------ 各类作业
    async def _klines(self, c: Klines1mSource, venue: Venue, market: MarketKind) -> None:
        symbol = self._plan.symbol
        end_ms = floor_minute(self._clock.now_ms())
        floor_ms = end_ms - self._tuning.catchup_max_min * MINUTE_MS
        bounds = self._store.bar_1m_bounds(venue, market, symbol)
        resume_ms = floor_ms if bounds is None else bounds[1] + MINUTE_MS
        if resume_ms < floor_ms:
            _log.warning(
                "klines_gap_left_to_backfill",
                venue=venue,
                market=market,
                gap_min=(floor_ms - resume_ms) // MINUTE_MS,
            )
        start_ms = max(resume_ms, floor_ms)
        if start_ms >= end_ms:
            return
        bars = await c.fetch_klines_1m(market, symbol, start_ms, end_ms)
        written = self._store.upsert_bars_1m(bars)
        _log.debug("klines_1m_collected", venue=venue, market=market, bars=written)

    async def _htf(self, c: KlinesHtfSource, venue: Venue, interval: HtfInterval) -> None:
        symbol = self._plan.symbol
        latest = self._store.bars_htf(venue, "perp", symbol, interval, 1)
        # 最新一根的下一根要到 open + 2×周期 才收盘；在那之前没有新数据可拉。
        fresh = latest and self._clock.now_ms() < latest[-1].open_ms + 2 * HTF_MS[interval]
        if fresh and not self._plan.htf_force:
            return
        bars = await c.fetch_klines_htf("perp", symbol, interval, self._plan.htf_limits[interval])
        self._store.upsert_bars_htf(bars)
        _log.debug("klines_htf_collected", venue=venue, interval=interval, bars=len(bars))

    async def _oi(self, c: OiSource, symbol: str) -> None:
        self._store.insert_oi([await c.fetch_oi(symbol)])

    async def _funding(self, c: FundingSource, symbol: str) -> None:
        self._store.insert_funding([await c.fetch_funding(symbol)])

    async def _prices(self, c: PriceSource, symbol: str) -> None:
        self._store.insert_prices([await c.fetch_prices(symbol)])

    async def _book(self, c: BookSource, market: MarketKind) -> None:
        snap = await c.fetch_book(market, self._plan.symbol, self._plan.book_depth_pct)
        self._store.insert_book(snap)

    async def _hl(self) -> None:
        assert self._sources.hl is not None  # noqa: S101 plan_jobs 已检查
        ctx = await self._sources.hl.fetch_asset_ctx(self._plan.symbol)
        self._store.insert_oi([ctx.to_oi()])
        self._store.insert_funding([ctx.to_funding()])
        self._store.insert_prices([ctx.to_prices()])

    async def _chain(self) -> None:
        assert self._sources.options is not None  # noqa: S101
        self._store.save_option_chain(await self._sources.options.fetch_chain(self._plan.symbol))

    async def _dvol(self) -> None:
        assert self._sources.options is not None  # noqa: S101
        self._store.insert_dvol(await self._sources.options.fetch_dvol(self._plan.symbol))

    async def _dvol_history(self) -> None:
        """DVOL 日度历史（可选作业：失败只记日志，下一轮再试）。"""
        source, days = _dvol_history_source(self._sources), self._plan.dvol_history_days
        if source is None or days is None:
            return
        end_ms = self._clock.now_ms()
        try:
            points = await source.fetch_dvol_history(
                self._plan.symbol, end_ms - round(days * DAY_MS), end_ms
            )
            written = self._store.upsert_dvol(points)
        except Exception as exc:
            _log.warning(
                "dvol_history_failed", error=type(exc).__name__,
                detail=str(exc)[: self._tuning.error_chars],
            )  # fmt: skip
            return
        self.optional_done.add(DVOL_HISTORY)
        _log.info("dvol_history_collected", days=days, points=len(points), written=written)

    async def _caps(self) -> None:
        assert self._sources.macro is not None  # noqa: S101
        caps = await self._sources.macro.fetch_stablecoin_caps(self._plan.stablecoin_days)
        self._store.upsert_stablecoin_caps(caps)

    # ------------------------------------------------------------ 执行
    def _fail(self, venue: str, name: str, reason: str) -> None:
        self._errors.setdefault(venue, []).append(f"{name}: {reason}"[: self._tuning.error_chars])

    async def _guarded(self, venue: str, name: str, job: _Job) -> None:
        try:
            await job()
        except Exception as exc:  # 单个采集作业失败不许影响其余作业
            _log.warning(
                "collect_job_failed", venue=venue, job=name, error=type(exc).__name__,
                detail=str(exc)[: self._tuning.error_chars],
            )  # fmt: skip
            self._fail(venue, name, f"{type(exc).__name__}: {exc}")

    async def run(self) -> Mapping[str, str]:
        tasks = {
            asyncio.ensure_future(self._guarded(venue, name, job)): (venue, name)
            for venue, name, job in self._jobs
        }
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=self._plan.budget_s)
            for task in pending:
                task.cancel()
                venue, name = tasks[task]
                _log.warning("collect_job_over_budget", venue=venue, job=name)
                self._fail(venue, name, _OVER_BUDGET)
            await asyncio.gather(*pending, return_exceptions=True)
        joiner = "; "
        return MappingProxyType(
            {
                venue: joiner.join(reasons)[: self._tuning.error_chars]
                for venue, reasons in self._errors.items()
            }
        )

    @property
    def job_count(self) -> int:
        return len(self._jobs)

    @property
    def venue_count(self) -> int:
        return len({venue for venue, _name, _job in self._jobs})


async def collect_round(
    sources: Sources, store: Store, clock: Clock, plan: CollectPlan, tuning: Tuning
) -> CollectReport:
    """跑一轮采集。不抛异常（任务被取消除外）：失败全部体现在 `CollectReport.errors`。"""
    started_ms = clock.now_ms()
    round_ = _Round(sources, store, clock, plan, tuning)
    round_.plan_jobs()
    errors = await round_.run()
    report = CollectReport(
        jobs=round_.job_count,
        duration_ms=clock.now_ms() - started_ms,
        errors=errors,
        venues=round_.venue_count,
        optional_done=frozenset(round_.optional_done),
    )
    _log.info(
        "collect_done",
        jobs=report.jobs,
        duration_ms=report.duration_ms,
        failed_venues=sorted(errors),
        with_options=plan.with_options,
        with_macro=plan.with_macro,
    )
    return report
