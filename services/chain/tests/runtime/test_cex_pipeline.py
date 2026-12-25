"""CEX 取数一侧：取数循环、历史补齐的暂存库、大额成交流、只读市场库的读法。"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import replace
from itertools import pairwise
from typing import Any

import pytest

from chain.collectors.cex.backfill import DEFAULT_PLAN
from chain.domain import BigTradeCell, LiqOrder
from chain.errors import StorageError
from chain.ports import CexCollector
from chain.runtime.big_trades import BigTradeIngest
from chain.runtime.cex_feed import CexFeed, next_poll_ms
from chain.runtime.cex_part import grace_ms
from chain.runtime.cex_series import Series, StagedCexStore, series_of
from chain.runtime.market_view import last_price, market_ready, settled_end
from chain.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS, STEP5_MS
from chain.testing import (
    NOW_MS,
    FakeBigTradeStream,
    FakeBinance,
    FakeBybit,
    FakeMarketReader,
    FakeOkx,
    ManualClock,
    MemoryChainStore,
    make_bars,
    make_oi_points,
)
from netkit import HttpRequestError

from .harness import FAST, RULES, bars, clock_at

GRACE = grace_ms(RULES.cex, FAST)


def cell(minute: int, tier: int = 3, venue: str = "binance") -> BigTradeCell:
    return BigTradeCell(venue, "BTC", minute * MINUTE_MS, 97_000.0, tier, 60.0, 0.0, 1)  # type: ignore[arg-type]


def make_feed(
    collectors: Sequence[CexCollector], store: MemoryChainStore, clock: ManualClock, sleep: Any
) -> CexFeed:
    return CexFeed(
        collectors, store, symbol="BTC", rules=RULES.cex, mmr_refresh_h=24, interval_s=300,
        repair_interval_s=21_600, clock=clock, sleep=sleep,
    )  # fmt: skip


async def no_sleep(_seconds: float) -> None:
    await asyncio.sleep(0)


# ---------------------------------------------------------------- 取数循环
def test_next_poll_is_after_the_boundary_plus_delay() -> None:
    assert next_poll_ms(NOW_MS, STEP5_MS, 75_000) == NOW_MS + 75_000
    assert next_poll_ms(NOW_MS + 75_000, STEP5_MS, 75_000) == NOW_MS + STEP5_MS + 75_000


def test_series_match_the_venues_capabilities() -> None:
    clock = clock_at()
    names = [s.name for s in series_of(FakeBybit(clock))]
    assert names == ["bybit.oi.5m", "bybit.ratio.all_account.5m"]
    okx = [s.name for s in series_of(FakeOkx(clock))]
    assert "okx.taker.1h" in okx
    assert len(okx) == 2 + 6 + 1


async def test_poll_stores_points_orders_and_tiers() -> None:
    clock, store = clock_at(75_000), MemoryChainStore()
    order = LiqOrder("okx", "BTC", NOW_MS - 1_000, "long", 2.0, 96_500.0, "bankruptcy")
    feed = make_feed([FakeBinance(clock), FakeOkx(clock, orders=(order,))], store, clock, no_sleep)
    await feed.poll()
    assert store.oi_points("binance", "BTC", "5m", NOW_MS, NOW_MS + 1)
    assert store.ratio_points("okx", "BTC", "top_position", "1h", NOW_MS, NOW_MS + 1)
    assert store.liq_orders("BTC", 0, 2**60) == (order,)
    assert {t.venue for t in store.mmr_tiers("BTC")} == {"okx"}
    assert feed.errors == {}


async def test_late_points_are_retried_and_one_venue_failing_is_isolated() -> None:
    clock, store = clock_at(75_000), MemoryChainStore()
    binance, bybit = FakeBinance(clock), FakeBybit(clock)
    binance.base.fail.add("fetch_oi_history")
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 2:
            binance.base.fail.clear()

    feed = make_feed([binance, bybit], store, clock, sleep)
    await feed.poll()
    assert len(slept) == 2
    assert feed.errors == {}
    assert store.oi_points("binance", "BTC", "5m", NOW_MS, NOW_MS + 1)
    # 已经拿到新点的那一所不跟着重试
    assert len(bybit.base.called("fetch_oi_history")) == 1


async def test_exhausted_retries_are_reported_as_errors() -> None:
    clock, store = clock_at(75_000), MemoryChainStore()
    binance = FakeBinance(clock)
    binance.base.fail.add("fetch_oi_history")
    feed = make_feed([binance, FakeBybit(clock)], store, clock, no_sleep)
    await feed.poll()
    assert set(feed.errors) == {"binance"}
    assert "oi" in feed.errors["binance"]
    assert store.oi_points("bybit", "BTC", "5m", NOW_MS, NOW_MS + 1)


async def test_repair_fills_history_once_and_is_idempotent() -> None:
    clock, store = clock_at(), MemoryChainStore()
    binance = FakeBinance(clock)
    feed = make_feed([binance], store, clock, no_sleep)
    assert await feed.repair()
    points = store.oi_points("binance", "BTC", "5m", 0, 2**60)
    assert points[-1].ts_ms - points[0].ts_ms >= 29.9 * DAY_MS
    asked = len(binance.base.calls)
    assert await feed.repair()
    assert len(binance.base.calls) == asked
    assert store.oi_points("binance", "BTC", "5m", 0, 2**60) == points


async def test_run_repairs_before_the_first_computation() -> None:
    clock, store = clock_at(), MemoryChainStore()
    seen: list[int] = []
    done = asyncio.Event()

    async def on_data() -> None:
        seen.append(len(store.oi_points("bybit", "BTC", "5m", 0, 2**60)))
        if len(seen) == 2:
            done.set()

    async def sleep(seconds: float) -> None:
        clock.advance(round(seconds * 1000))
        await asyncio.sleep(0)

    task = asyncio.create_task(make_feed([FakeBybit(clock)], store, clock, sleep).run(on_data))
    await asyncio.wait_for(done.wait(), 5)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert seen[0] > 8_000


async def test_failed_repair_comes_back_early() -> None:
    clock, store = clock_at(), MemoryChainStore()
    bybit = FakeBybit(clock)
    bybit.base.fail |= {"fetch_oi_history", "fetch_ratios"}
    feed = make_feed([bybit], store, clock, no_sleep)
    assert not await feed.repair()
    assert feed._repair_due_ms["bybit"] - clock.now_ms() == 1_800_000


async def run_feed(feed: CexFeed, on_data: Any, done: asyncio.Event) -> None:
    """跑到 `done` 为止再取消；后台任务自己先停了就直接报它的错，不干等到超时。"""
    task = asyncio.create_task(feed.run(on_data))
    try:
        waiting = asyncio.create_task(done.wait())
        async with asyncio.timeout(60):
            await asyncio.wait({task, waiting}, return_when=asyncio.FIRST_COMPLETED)
        if not done.is_set():
            await task
    finally:
        waiting.cancel()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_one_hanging_venue_does_not_stop_the_other_two() -> None:
    """一所完全不回应：补历史、每轮取数都只耽误它自己，另两所仍按 5 分钟一轮出数据。"""
    clock, store = clock_at(80_000), MemoryChainStore()
    binance, bybit, okx = FakeBinance(clock), FakeBybit(clock), FakeOkx(clock)
    okx.base.hang |= {"fetch_oi_history", "fetch_ratios", "fetch_taker", "fetch_liq_orders"}
    rounds: list[int] = []
    done = asyncio.Event()

    async def on_data() -> None:
        now_ms = clock.now_ms()
        assert store.oi_points("binance", "BTC", "5m", now_ms - STEP5_MS, now_ms)
        assert store.oi_points("bybit", "BTC", "5m", now_ms - STEP5_MS, now_ms)
        rounds.append(now_ms)
        if len(rounds) == 3:
            done.set()

    async def sleep(seconds: float) -> None:
        clock.advance(round(seconds * 1000))
        await asyncio.sleep(0)

    feed = CexFeed(
        [okx, binance, bybit], store, symbol="BTC", rules=RULES.cex, mmr_refresh_h=24,
        interval_s=300, repair_interval_s=21_600, clock=clock, sleep=sleep,
        # 时限按真实时间算：正常的两所也受它约束，太短时机器一慢它们也会被判超时
        poll_limit_s=1.0, first_repair_s=2.0,
    )  # fmt: skip
    await run_feed(feed, on_data, done)
    assert max(b - a for a, b in pairwise(rounds)) <= STEP5_MS
    assert set(feed.errors) == {"okx"}
    assert store.oi_points("binance", "BTC", "5m", 0, 2**60)[0].ts_ms < NOW_MS - 29 * DAY_MS


async def test_unreachable_venue_skips_the_rest_of_its_series() -> None:
    """连不上时每条序列都要等满超时：第一条失败就放下，不把一轮的时间全耗在它身上。"""
    clock, store = clock_at(75_000), MemoryChainStore()
    okx = FakeOkx(clock)
    asked: list[str] = []

    async def refuse(*_args: Any, **_kwargs: Any) -> Any:
        asked.append("oi")
        raise HttpRequestError("连不上", path="/x", attempts=3)

    okx.fetch_oi_history = refuse  # type: ignore[method-assign]
    feed = make_feed([okx], store, clock, no_sleep)
    await feed.poll()
    assert len(asked) == 1 + RULES.cex.fetch.retries
    assert okx.base.called("fetch_ratios") == []
    assert set(feed.errors) == {"okx"}


async def test_hourly_taker_is_fetched_again_once_it_is_final() -> None:
    """OKX 的 1 小时主动买卖量约在整点后 150 秒定稿：不等下一个 5 分钟边界。"""
    clock, store = clock_at(75_000), MemoryChainStore()
    okx = FakeOkx(clock)
    real, ready_ms = okx.fetch_taker, NOW_MS + 150_000
    calls: list[int] = []
    done = asyncio.Event()

    async def late(*args: Any, **kwargs: Any) -> Any:
        points = await real(*args, **kwargs)
        final_ms = NOW_MS if clock.now_ms() >= ready_ms else NOW_MS - HOUR_MS
        return tuple(p for p in points if p.ts_ms < final_ms)

    okx.fetch_taker = late  # type: ignore[method-assign]

    async def on_data() -> None:
        calls.append(clock.now_ms())
        if len(calls) == 2:
            done.set()

    async def sleep(seconds: float) -> None:
        clock.advance(round(seconds * 1000))
        await asyncio.sleep(0)

    await run_feed(make_feed([okx], store, clock, sleep), on_data, done)
    assert calls[1] - NOW_MS == 155_000
    assert store.taker_points("okx", "BTC", "1h", NOW_MS - HOUR_MS, NOW_MS)


async def test_half_filled_hourly_taker_is_replaced_by_a_later_poll() -> None:
    """交易所先挂出半截数、之后才补全：每一轮都往回重取，库里的旧值会被换掉。"""
    clock, store = clock_at(75_000), MemoryChainStore()
    okx = FakeOkx(clock)
    real = okx.fetch_taker
    share = 0.48

    async def partial(*args: Any, **kwargs: Any) -> Any:
        points = await real(*args, **kwargs)
        return [
            replace(p, buy_base=p.buy_base * share, sell_base=p.sell_base * share) for p in points
        ]

    def total() -> float:
        (point,) = store.taker_points("okx", "BTC", "1h", NOW_MS - HOUR_MS, NOW_MS)
        return point.buy_base + point.sell_base

    okx.fetch_taker = partial  # type: ignore[method-assign]
    feed = make_feed([okx], store, clock, no_sleep)
    await feed.poll()
    assert total() == pytest.approx(48.0)
    share = 1.0
    clock.advance(15 * MINUTE_MS)
    await feed.poll()
    assert total() == pytest.approx(100.0)


async def test_staged_store_puts_failed_writes_back() -> None:
    class Flaky(MemoryChainStore):
        broken = True

        def upsert_oi(self, points: Any) -> int:
            if self.broken:
                raise StorageError("写不进")
            return super().upsert_oi(points)

    store = Flaky()
    staged = StagedCexStore(store)
    plan = DEFAULT_PLAN["binance"][0]
    await staged.load([Series("binance", plan)], "BTC", NOW_MS)
    cex_store = staged.as_store()
    cex_store.upsert_oi(make_oi_points("binance", NOW_MS - HOUR_MS, [1.0, 2.0, 3.0]))
    assert len(cex_store.oi_points("binance", "BTC", "5m", 0, 2**60)) == 3
    with pytest.raises(StorageError):
        await staged.flush()
    store.broken = False
    await staged.flush()
    assert len(store.oi_points("binance", "BTC", "5m", 0, 2**60)) == 3


# ---------------------------------------------------------------- 大额成交流
async def test_big_trades_are_buffered_and_stored() -> None:
    clock, store = clock_at(), MemoryChainStore()
    ingest = BigTradeIngest(store, "BTC", max_rows=100)
    task = asyncio.create_task(
        ingest.consume(FakeBigTradeStream("binance", clock, (cell(2), cell(1))))
    )
    for _ in range(10):
        await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert await ingest.flush()
    stored = store.big_trades("BTC", 0, 2**60)
    assert [c.open_ms for c in stored] == [MINUTE_MS, 2 * MINUTE_MS]
    assert await ingest.flush()  # 没有新的：什么都不写


async def test_big_trades_survive_a_store_failure() -> None:
    class Flaky(MemoryChainStore):
        broken = True

        def upsert_big_trades(self, cells: Any) -> int:
            if self.broken:
                raise StorageError("写不进")
            return super().upsert_big_trades(cells)

    clock, store = clock_at(), Flaky()
    ingest = BigTradeIngest(store, "BTC", max_rows=4)
    items = tuple(cell(i) for i in range(6))
    task = asyncio.create_task(ingest.consume(FakeBigTradeStream("binance", clock, items)))
    for _ in range(20):
        await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert not await ingest.flush()
    store.broken = False
    assert await ingest.flush()
    kept = store.big_trades("BTC", 0, 2**60)
    assert kept[-1].open_ms == 5 * MINUTE_MS  # 溢出丢的是最旧的
    assert len(kept) < 6


# ---------------------------------------------------------------- 只读市场库
def test_price_needs_a_recent_bar() -> None:
    clock = clock_at()
    market = FakeMarketReader(clock, bars=make_bars(NOW_MS - 5 * MINUTE_MS, [96_000.0]))
    assert last_price(market, "BTC", NOW_MS, 10) == 96_000.0
    assert last_price(market, "BTC", NOW_MS + 20 * MINUTE_MS, 10) is None
    market.broken = True
    assert last_price(market, "BTC", NOW_MS, 10) is None
    assert not market_ready(market, "BTC")


def test_boundary_waits_for_oi_then_gives_up() -> None:
    store = MemoryChainStore()
    market = FakeMarketReader(clock_at(), bars=bars(NOW_MS + 2 * MINUTE_MS))

    def end(now_ms: int) -> int:
        return settled_end(
            market, store, "binance", "BTC", now_ms, step_ms=HOUR_MS, grace_ms=240_000
        )

    assert end(NOW_MS + 60_000) == NOW_MS - HOUR_MS
    store.upsert_oi(make_oi_points("binance", NOW_MS, [80_000.0]))
    assert end(NOW_MS + 60_000) == NOW_MS
    assert end(NOW_MS + 90 * MINUTE_MS) == NOW_MS  # 行情停在 08:02：推进不过去
    empty = MemoryChainStore()
    assert (
        settled_end(
            market, empty, "okx", "BTC", NOW_MS + 240_000, step_ms=HOUR_MS, grace_ms=240_000
        )
        == NOW_MS
    )
    quiet = FakeMarketReader(clock_at())
    assert settled_end(quiet, store, "okx", "BTC", NOW_MS, step_ms=HOUR_MS, grace_ms=1) == 0
