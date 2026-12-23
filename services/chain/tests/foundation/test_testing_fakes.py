"""测试替身本身：满足端口协议，行为与协议的约定一致。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from chain import ports
from chain.domain import BigTradeCell, LiqMinute, LiqOrder, StreamGap
from chain.errors import MarketDbError
from chain.testing import (
    NOW_MS,
    FakeBigTradeStream,
    FakeBinance,
    FakeBudget,
    FakeBybit,
    FakeCexCollector,
    FakeHlInfo,
    FakeHlStream,
    FakeLeaderboard,
    FakeMarketReader,
    FakeOkx,
    ManualClock,
    MemoryChainStore,
    assert_no_full_address,
    make_account,
    make_bars,
    make_ctx,
    make_fill,
    make_leader_row,
    make_position,
    make_settings,
    make_trade,
    synthetic_address,
)
from contract import addr_short
from contract.samples import build_hl_positions_block
from netkit import CollectorError
from sentinelkit import DeliveryStore

HOUR_MS = 3_600_000


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(NOW_MS)


async def _take[T](stream: AsyncIterator[T], count: int) -> list[T]:
    return [await asyncio.wait_for(anext(stream), 1) for _ in range(count)]


def test_every_fake_satisfies_its_port(clock: ManualClock) -> None:
    budget = FakeBudget(clock)
    assert isinstance(budget, ports.HlBudget)
    assert isinstance(FakeHlInfo(clock, budget), ports.HlInfoSource)
    assert isinstance(FakeLeaderboard(clock), ports.HlLeaderboardSource)
    assert isinstance(FakeHlStream(clock), ports.HlStream)
    assert isinstance(FakeBigTradeStream("okx", clock), ports.BigTradeStream)
    assert isinstance(FakeMarketReader(clock), ports.MarketReader)
    store = MemoryChainStore()
    assert isinstance(store, ports.ChainStore)
    narrow: DeliveryStore = store
    assert narrow.deliveries_for([]) == ()


@pytest.mark.parametrize(
    ("fake", "taker", "orders", "tiers", "kinds"),
    [(FakeBinance, False, False, False, 3), (FakeBybit, False, False, True, 1),
     (FakeOkx, True, True, True, 3)],
)  # fmt: skip
def test_cex_capabilities_match_reality(
    clock: ManualClock, fake: type[FakeCexCollector], taker: bool, orders: bool, tiers: bool,
    kinds: int,
) -> None:  # fmt: skip
    collector = fake(clock)
    assert isinstance(collector, ports.CexCollector)
    assert isinstance(collector, ports.OiHistorySource)
    assert isinstance(collector, ports.RatioSource)
    assert isinstance(collector, ports.TakerVolumeSource) is taker
    assert isinstance(collector, ports.LiqOrderSource) is orders
    assert isinstance(collector, ports.MmrTierSource) is tiers
    assert len(collector.ratio_kinds) == kinds


async def test_cex_series_are_aligned_and_half_open(clock: ManualClock) -> None:
    okx = FakeOkx(clock, orders=(LiqOrder("okx", "BTC", NOW_MS, "long", 1.0, 9e4, "bankruptcy"),))
    start, end = NOW_MS - HOUR_MS + 1, NOW_MS
    oi = await okx.fetch_oi_history("BTC", start, end, "5m")
    assert [p.ts_ms % 300_000 for p in oi] == [0] * 11
    assert start <= oi[0].ts_ms
    assert oi[-1].ts_ms < end
    ratios = await okx.fetch_ratios("BTC", "top_position", start, end, "5m")
    assert all(0 < p.long_share < 1 for p in ratios)
    assert len(await okx.fetch_taker("BTC", NOW_MS - 2 * HOUR_MS, NOW_MS, "1h")) == 2
    assert len(await okx.fetch_liq_orders("BTC", NOW_MS)) == 1
    assert await okx.fetch_liq_orders("BTC", NOW_MS + 1) == []
    assert [t.tier for t in await okx.fetch_mmr_tiers("BTC")] == [1, 2]
    with pytest.raises(ValueError, match="不支持"):
        await FakeBybit(clock).fetch_ratios("BTC", "top_position", start, end, "5m")


async def test_injected_failures_health_and_close(clock: ManualClock) -> None:
    binance = FakeBinance(clock)
    binance.base.fail.add("fetch_oi_history")
    binance.base.ok = False
    with pytest.raises(CollectorError):
        await binance.fetch_oi_history("BTC", 0, 1, "5m")
    assert binance.base.called("fetch_oi_history") == [("fetch_oi_history", 0, 1, "5m")]
    assert (binance.health().source, binance.health().ok) == ("binance.futures_data", False)
    await binance.aclose()
    assert binance.base.closed == 1
    binance.base.hang.add("fetch_ratios")
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(binance.fetch_ratios("BTC", "all_account", 0, 1, "5m"), 0.01)


async def test_hl_info_goes_through_the_budget(clock: ManualClock) -> None:
    budget = FakeBudget(clock)
    info = FakeHlInfo(clock, budget)
    account = make_account(1, make_position(1))
    info.accounts[account.address] = account
    info.fills_by_address[account.address] = (
        make_fill(1, 2, "buy", 1.0, 0.0, ts_ms=NOW_MS), make_fill(1, 1, "buy", 1.0, 0.0,
                                                                  ts_ms=NOW_MS - 5),
    )  # fmt: skip
    assert await info.fetch_account(account.address, category="hot") == account
    assert (await info.fetch_account(synthetic_address(2), category="probe")).positions == ()
    fills = await info.fetch_fills(account.address, 0, NOW_MS + 1, category="profile")
    assert [f.tid for f in fills] == [1, 2]
    assert (await info.fetch_ctx("BTC")).ts_ms == NOW_MS
    assert budget.spent == [(2, "hot"), (2, "probe"), (20, "profile"), (20, "cold")]
    usage = budget.usage()
    assert usage.used_60s == 44
    assert usage.by_category == {"hot": 2, "probe": 2, "profile": 20, "cold": 20}
    info.fail_addresses.add(account.address)
    with pytest.raises(CollectorError):
        await info.fetch_account(account.address, category="hot")
    await info.fetch_account(synthetic_address(3), category="hot")
    budget.note_rate_limited()
    assert budget.usage().n_429_24h == 1
    assert info.health().ok
    await info.aclose()


@pytest.mark.parametrize(("cost", "category"), [(0, "hot"), (2, "unknown")])
async def test_budget_rejects_bad_arguments(clock: ManualClock, cost: int, category: str) -> None:
    with pytest.raises(ValueError, match="非法"):
        await FakeBudget(clock).acquire(cost, category)


async def test_leaderboard_honours_the_validator(clock: ManualClock) -> None:
    board = FakeLeaderboard(clock, rows=(make_leader_row(1, month_pnl=5e4),))
    first = await board.fetch(None)
    assert (len(first.rows), first.not_modified) == (1, False)
    again = await board.fetch(first.validator)
    assert (again.rows, again.not_modified) == ((), True)
    assert board.health().source == "hyperliquid.leaderboard"
    await board.aclose()


async def test_stream_replays_then_waits(clock: ManualClock) -> None:
    gap = StreamGap("BTC", NOW_MS, NOW_MS + 5)
    trade = make_trade(1, 1, 2)
    state = make_account(1)
    stream = FakeHlStream(
        clock, trade_items=(gap, trade), ctx_items=(make_ctx(),),
        account_items={state.address: (state,)},
    )  # fmt: skip
    trades = stream.trades("BTC")
    assert await _take(trades, 2) == [gap, trade]
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(anext(trades), 0.01)
    assert await _take(stream.ctx("BTC"), 1) == [make_ctx()]
    assert await _take(stream.accounts([state.address]), 1) == [state]
    with pytest.raises(ValueError, match="至多"):
        stream.accounts([synthetic_address(i) for i in range(11)])
    assert stream.health().ok
    await stream.aclose()


async def test_big_trade_stream(clock: ManualClock) -> None:
    cell = BigTradeCell("bybit", "BTC", NOW_MS, 97_000.0, 2, 6.0, 0.0, 1)
    stream = FakeBigTradeStream("bybit", clock, items=(cell,))
    assert await _take(stream.cells("BTC"), 1) == [cell]
    assert stream.health().source == "bybit.big.ws"
    await stream.aclose()


def test_market_reader(clock: ManualClock) -> None:
    bars = make_bars(NOW_MS - 180_000, [97_000.0, 97_010.0, 97_020.0])
    liq = LiqMinute("binance", "BTC", NOW_MS - 60_000, 1e5, 0.0, True, True)
    reader = FakeMarketReader(clock, bars=tuple(reversed(bars)), liqs=(liq,))
    assert reader.bars_1m("binance", "perp", "BTC", NOW_MS - 180_000, NOW_MS - 60_000) == bars[:2]
    assert reader.latest_bar_ms("binance", "perp", "BTC") == NOW_MS - 60_000
    assert reader.latest_bar_ms("okx", "perp", "BTC") is None
    assert reader.liq_minutes("BTC", 0, NOW_MS) == (liq,)
    assert reader.health().ok
    reader.available = False
    assert (reader.bars_1m("binance", "perp", "BTC", 0, NOW_MS), reader.health().ok) == ((), False)
    assert reader.liq_minutes("BTC", 0, NOW_MS) == ()
    reader.broken = True
    with pytest.raises(MarketDbError):
        reader.liq_minutes("BTC", 0, NOW_MS)
    reader.close()
    assert reader.closed == 1


def test_full_address_check() -> None:
    assert_no_full_address(build_hl_positions_block())
    assert_no_full_address(addr_short(synthetic_address(1)))
    with pytest.raises(AssertionError, match="1 个完整地址") as caught:
        assert_no_full_address(f"地址 {synthetic_address(1)}")
    assert synthetic_address(1) not in str(caught.value)


def test_clock_and_settings(clock: ManualClock) -> None:
    clock.advance(5)
    assert clock.now_ms() == NOW_MS + 5
    with pytest.raises(ValueError, match="倒退"):
        clock.advance(-1)
    assert make_settings(cex_venues=("okx",)).cex_venues == ("okx",)
