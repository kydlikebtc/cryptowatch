"""CEX 取数：启动时补历史，之后每个 5 分钟边界过后取新点（规格 3.2 / 3.3 / 6.4）。

交易所公布 5 分钟统计有一两分钟的滞后，所以边界后先等 `fetch.delay_s`，新点还没出现再重试几次。
失败的下一次自动从上次成功的位置接着取。

三所互不拖累：每所每轮有总时限，请求连不上就跳过它这一次剩下的序列；补历史在各自的后台任务里做。
历史晚到不要紧：计算那一侧按输入回执（`chain.runtime.receipts`）发现后会从零重建那一所。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Final

from chain.collectors.cex.backfill import run_cex_backfill
from chain.domain import CexVenue
from chain.ports import CexCollector, CexStore, LiqOrderSource, MmrTierSource
from chain.rules import CexRules
from chain.runtime.cex_series import Series, StagedCexStore, series_of, sync_window
from chain.runtime.scheduler import Sleep
from chain.runtime.tuning import DAY_MS, HOUR_MS, S_MS, STEP5_MS, floor_to
from common.clock import Clock
from common.logging import get_logger
from netkit import HttpRequestError

__all__ = ["CexFeed", "next_poll_ms"]

_log = get_logger(__name__)
_OVERLAP_STEPS: Final = 2
"""每次往回多取几个点：刚公布的点偶尔会被修正。"""
_ORDERS_OVERLAP_MS: Final = 10 * 60 * S_MS
_FLUSH_S: Final = 2.0
_REPAIR_RETRY_MS: Final = 30 * 60 * S_MS


def next_poll_ms(now_ms: int, interval_ms: int, delay_ms: int) -> int:
    """下一次取数的时刻：第一个满足「周期边界 + 滞后 > 现在」的时刻。"""
    return floor_to(now_ms - delay_ms, interval_ms) + interval_ms + delay_ms


class CexFeed:
    """各所的取数循环。只负责把数据写进库，计算在慢车道的另一半。

    Args:
        poll_limit_s: 一所一轮取数的总时限（含等新点的重试），到点就放下，下一轮接着取。
        first_repair_s: 启动后第一次计算之前最多等补历史多久：正常一两分钟就齐，等一下免得先算一遍
            缺历史的；某一所连不上时到点就不等它了。
        taker_ready_s: 整点后多久 1 小时主动买卖量通常已经收全（OKX），那时再单独取一次；偶尔更晚，
            靠之后每一轮往回重取。
    """

    def __init__(
        self,
        collectors: Sequence[CexCollector],
        store: CexStore,
        *,
        symbol: str,
        rules: CexRules,
        mmr_refresh_h: float,
        interval_s: int,
        repair_interval_s: float,
        clock: Clock,
        sleep: Sleep = asyncio.sleep,
        error_chars: int = 200,
        poll_limit_s: float = 90.0,
        first_repair_s: float = 120.0,
        taker_ready_s: float = 155.0,
    ) -> None:
        self._collectors = tuple(collectors)
        self._store = store
        self._symbol = symbol
        self._rules = rules
        self._mmr_ms = round(mmr_refresh_h * HOUR_MS)
        self._interval_ms = interval_s * S_MS
        self._repair_ms = round(repair_interval_s * S_MS)
        self._clock = clock
        self._sleep = sleep
        self._error_chars = error_chars
        self._poll_limit_s = poll_limit_s
        self._first_repair_s = first_repair_s
        self._taker_ready_ms = round(taker_ready_s * S_MS)
        self._series = {c.venue: series_of(c) for c in self._collectors}
        self._last: dict[str, int] = {}
        self._orders_ok_ms: int | None = None
        self._mmr_ok: dict[CexVenue, int] = {}
        self._repair_due_ms: dict[CexVenue, int] = {}
        self._repairs: dict[CexVenue, asyncio.Task[bool]] = {}
        self._errors: dict[tuple[CexVenue, str], str] = {}

    @property
    def errors(self) -> Mapping[CexVenue, str]:
        """最近一次取数仍然失败的场所 → 原因（采集器自报正常但确实没取到的，以它为准）。"""
        return {venue: reason for (venue, _what), reason in self._errors.items()}

    async def run(self, on_data: Callable[[], Awaitable[object]]) -> None:
        """常驻直到被取消：按 5 分钟边界取数并通知计算，补历史在后台进行。"""
        try:
            self._start_repairs()
            await asyncio.wait(self._repairs.values(), timeout=self._first_repair_s)
            while True:
                self._start_repairs()
                await self.poll()
                await on_data()
                if await self._poll_hourly_taker():
                    await on_data()
                delay_ms = round(self._rules.fetch.delay_s * S_MS)
                now_ms = self._clock.now_ms()
                wait_ms = next_poll_ms(now_ms, self._interval_ms, delay_ms) - now_ms
                await self._sleep(wait_ms / S_MS)
        finally:
            running = tuple(self._repairs.values())
            for task in running:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)

    # ------------------------------------------------------------ 补历史
    async def repair(self) -> bool:
        """补齐各所历史里的缺口（已齐的分片只核对条数）；返回是否全部补齐。"""
        return all(await asyncio.gather(*(self._repair(c) for c in self._collectors)))

    def _start_repairs(self) -> None:
        """到点的所各起一个后台任务；上一个还没跑完的不重复起。"""
        now_ms = self._clock.now_ms()
        for collector in self._collectors:
            venue, running = collector.venue, self._repairs.get(collector.venue)
            if running is not None and not running.done():
                continue
            if now_ms >= self._repair_due_ms.get(venue, 0):
                self._repairs[venue] = asyncio.create_task(
                    self._repair(collector), name=f"cex-repair-{venue}"
                )

    async def _repair(self, collector: CexCollector) -> bool:
        """补一所的历史；没补齐（含写库失败）就早点再来。不抛异常，取消除外。"""
        venue, now_ms = collector.venue, self._clock.now_ms()
        try:
            complete = await self._fill_history(collector, now_ms)
        except Exception as exc:
            complete = False
            _log.exception("cex_repair_failed", venue=venue, error=type(exc).__name__)
        again_ms = self._repair_ms if complete else min(self._repair_ms, _REPAIR_RETRY_MS)
        self._repair_due_ms[venue] = now_ms + again_ms
        _log.info("cex_repaired", venue=venue, complete=complete, again_ms=again_ms)
        return complete

    async def _fill_history(self, collector: CexCollector, now_ms: int) -> bool:
        staged = StagedCexStore(self._store)
        await staged.load(self._series[collector.venue], self._symbol, now_ms)
        job = asyncio.ensure_future(
            run_cex_backfill((collector,), staged.as_store(), self._symbol, clock=self._clock)
        )
        try:
            while not job.done():
                await asyncio.wait({job}, timeout=_FLUSH_S)
                await staged.flush()
            return (await job).complete
        finally:
            job.cancel()  # 已经结束时无效果；只在落库失败或停机时真的取消
            await asyncio.gather(job, return_exceptions=True)

    # ------------------------------------------------------------ 取新点
    async def poll(self, *, retry: bool = True) -> None:
        """取一遍新点；还没公布的序列隔 `retry_gap_s` 秒再问，至多 `retries` 次。

        Args:
            retry: `once` 命令不等，取到多少算多少。
        """
        boundary_ms = floor_to(self._clock.now_ms(), STEP5_MS)
        retries = self._rules.fetch.retries if retry else 0
        found = await asyncio.gather(
            *(self._poll_in_time(c, boundary_ms, retries) for c in self._collectors)
        )
        late = [name for names in found for name in names]
        _log.info("cex_polled", boundary_ms=boundary_ms, late=late, errors=self.errors)

    async def _poll_in_time(
        self, collector: CexCollector, boundary_ms: int, retries: int
    ) -> tuple[str, ...]:
        """一所的一轮；超时只记到它自己头上。返回到最后也没等到新点的序列。"""
        key = (collector.venue, "poll")
        try:
            async with asyncio.timeout(self._poll_limit_s):
                late = await self._poll_venue(collector, boundary_ms, retries)
        except TimeoutError:
            self._errors[key] = f"本轮取数超过 {self._poll_limit_s:g} 秒，剩下的下一轮再取"
            _log.warning("cex_poll_timeout", venue=collector.venue, limit_s=self._poll_limit_s)
            return self._late(self._series[collector.venue], boundary_ms)
        self._errors.pop(key, None)
        return late

    async def _poll_venue(
        self, collector: CexCollector, boundary_ms: int, retries: int
    ) -> tuple[str, ...]:
        pending = self._series[collector.venue]
        for attempt in range(1 + retries):
            if attempt:
                await self._sleep(self._rules.fetch.retry_gap_s)
            reachable = await self._sync_all(collector, pending)
            if not attempt and reachable:
                await self._poll_extras(collector)
            waiting = self._late(pending, boundary_ms)
            pending = tuple(item for item in pending if item.name in waiting)
            if not pending:
                break
        return tuple(item.name for item in pending)

    def _late(self, series: Sequence[Series], boundary_ms: int) -> tuple[str, ...]:
        """值得再等一等的：还没拿到边界上那一点的 5 分钟序列。"""
        return tuple(
            item.name
            for item in series
            if item.plan.res == "5m" and self._last.get(item.name, 0) < boundary_ms
        )

    async def _sync_all(self, collector: CexCollector, series: Sequence[Series]) -> bool:
        """依次取该所的各条序列；连不上就不再试剩下的（每条都要等满超时），返回是否连得上。"""
        for index, item in enumerate(series):
            failure = await self._guard(collector, item.name, self._sync(collector, item))
            if isinstance(failure, HttpRequestError):
                skipped = [left.name for left in series[index + 1 :]]
                _log.warning("cex_venue_unreachable", venue=collector.venue, skipped=skipped)
                return False
        return True

    async def _poll_hourly_taker(self) -> bool:
        """整点那一轮之后，等 1 小时主动买卖量大致收全再单独取一次；拿到了新点返回 True。

        它通常比 OI 晚一分多钟收全；等下一个 5 分钟边界的话，这一小时的批次要晚五分钟才出来。
        """
        now_ms = self._clock.now_ms()
        hour_ms = floor_to(now_ms, HOUR_MS)
        wanted_ms = hour_ms - HOUR_MS
        late = [
            (collector, item)
            for collector in self._collectors
            for item in self._series[collector.venue]
            if item.plan.metric == "taker" and self._last.get(item.name, 0) < wanted_ms
        ]
        if not late or now_ms - hour_ms >= STEP5_MS:
            return False
        await self._sleep(max(0, hour_ms + self._taker_ready_ms - now_ms) / S_MS)
        try:
            async with asyncio.timeout(self._poll_limit_s):
                for collector, item in late:
                    await self._guard(collector, item.name, self._sync(collector, item))
        except TimeoutError:
            _log.warning("cex_taker_timeout", series=[item.name for _, item in late])
        return any(self._last.get(item.name, 0) >= wanted_ms for _, item in late)

    # ------------------------------------------------------------ 内部
    async def _sync(self, collector: CexCollector, series: Series) -> None:
        now_ms = self._clock.now_ms()
        earliest = now_ms - series.page_ms
        last = self._last.get(series.name)
        start = earliest if last is None else max(earliest, last - _OVERLAP_STEPS * series.step_ms)
        newest = await sync_window(collector, series, self._store, self._symbol, start, now_ms + 1)
        if newest is not None:
            self._last[series.name] = max(newest, last or 0)

    async def _poll_extras(self, collector: CexCollector) -> None:
        if isinstance(collector, LiqOrderSource):
            await self._guard(collector, "liq_orders", self._sync_orders(collector))
        due = self._clock.now_ms() - self._mmr_ok.get(collector.venue, 0) >= self._mmr_ms
        if isinstance(collector, MmrTierSource) and due:
            await self._guard(collector, "mmr_tiers", self._sync_tiers(collector.venue, collector))

    async def _sync_orders(self, source: LiqOrderSource) -> None:
        now_ms = self._clock.now_ms()
        since = now_ms - DAY_MS
        if self._orders_ok_ms is not None:
            since = max(since, self._orders_ok_ms - _ORDERS_OVERLAP_MS)
        orders = await source.fetch_liq_orders(self._symbol, since)
        if orders:
            await asyncio.to_thread(self._store.insert_liq_orders, orders)
        self._orders_ok_ms = now_ms

    async def _sync_tiers(self, venue: CexVenue, source: MmrTierSource) -> None:
        tiers = await source.fetch_mmr_tiers(self._symbol)
        await asyncio.to_thread(self._store.replace_mmr_tiers, venue, self._symbol, tiers)
        self._mmr_ok[venue] = self._clock.now_ms()
        _log.info("cex_mmr_refreshed", venue=venue, tiers=len(tiers), first=tiers[0].mmr)

    async def _guard(
        self, collector: CexCollector, what: str, job: Awaitable[None]
    ) -> Exception | None:
        """单项失败只记下来，不影响同所的其他项，更不影响别的所；成功即清掉之前的失败。"""
        key = (collector.venue, what)
        try:
            await job
        except Exception as exc:
            reason = f"{what}: {type(exc).__name__}: {exc}"[: self._error_chars]
            self._errors[key] = reason
            _log.warning("cex_fetch_failed", venue=collector.venue, what=what, error=reason)
            return exc
        self._errors.pop(key, None)
        return None
