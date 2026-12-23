"""采集轮：落库、单个失败隔离、时间预算、增量续拉、周期门控。"""

from __future__ import annotations

from types import MappingProxyType

from market.domain import HtfInterval
from market.runtime.collect import CollectPlan, collect_round
from market.runtime.sources import Sources
from market.runtime.testing import ManualClock
from market.runtime.tuning import HOUR_MS, MINUTE_MS, Tuning, floor_minute
from market.storage.repo import MarketRepo

from .conftest import Venues

LIMITS: MappingProxyType[HtfInterval, int] = MappingProxyType({"1h": 30, "4h": 30, "1d": 55})
TUNING = Tuning(catchup_max_min=120)


def plan(*, budget_s: float = 5.0, options: bool = True, macro: bool = True) -> CollectPlan:
    return CollectPlan("BTC", budget_s, 3.0, LIMITS, options, macro, 14)


async def test_round_stores_everything_each_venue_supports(
    venues: Venues, repo: MarketRepo, clock: ManualClock
) -> None:
    report = await collect_round(venues.sources(), repo, clock, plan(), TUNING)

    assert report.errors == {}
    end = floor_minute(clock.now_ms())
    for venue, market in (("binance", "spot"), ("binance", "perp"), ("bybit", "perp"),
                          ("okx", "perp"), ("coinbase", "spot")):  # fmt: skip
        assert repo.count_bars_1m(venue, market, "BTC", 0, end) == 120  # type: ignore[arg-type]
    assert len(repo.bars_htf("binance", "perp", "BTC", "1d", 100)) == 55
    for venue in ("binance", "binance_coinm", "bybit", "okx", "hyperliquid"):
        assert len(repo.oi_snaps(venue, "BTC", 0, end * 2)) == 1  # type: ignore[arg-type]
    # Hyperliquid 接口给的是多空两侧之和（假场所给 250），入库折成单边
    assert repo.oi_snaps("hyperliquid", "BTC", 0, end * 2)[0].oi_base == 125.0
    hl_funding = repo.funding_snaps("hyperliquid", "BTC", 0, end * 2)
    assert hl_funding[0].interval_h == 1.0
    assert repo.price_snaps("coinbase", "BTC", 0, end * 2)[0].spot_price is not None
    assert venues.binance.called("fetch_book") == [("fetch_book", "spot", 3.0)]
    assert len(repo.latest_books("coinbase", "spot", "BTC", 5)) == 1
    assert repo.latest_option_chain("BTC") is not None
    assert repo.latest_dvol("BTC") is not None
    assert len(repo.stablecoin_caps(0, end * 2)) == 14
    assert report.jobs == 25


async def test_one_failing_collector_does_not_stop_the_others(
    venues: Venues, repo: MarketRepo, clock: ManualClock
) -> None:
    venues.bybit.fail = {"fetch_oi", "fetch_klines_1m"}
    venues.hl.fail = {"fetch_asset_ctx"}

    report = await collect_round(venues.sources(), repo, clock, plan(), TUNING)

    assert set(report.errors) == {"bybit", "hyperliquid"}
    assert "oi: CollectorError" in report.errors["bybit"]
    assert "klines_1m.perp" in report.errors["bybit"]
    assert report.failed("bybit")
    assert not report.failed("okx")
    end = clock.now_ms() * 2
    assert repo.oi_snaps("bybit", "BTC", 0, end) == ()
    assert len(repo.funding_snaps("bybit", "BTC", 0, end)) == 1  # 同一采集器的其他作业照常
    assert len(repo.oi_snaps("okx", "BTC", 0, end)) == 1


async def test_jobs_over_budget_are_cancelled_and_reported(
    venues: Venues, repo: MarketRepo, clock: ManualClock
) -> None:
    venues.okx.hang = {"fetch_funding"}

    report = await collect_round(venues.sources(), repo, clock, plan(budget_s=0.2), TUNING)

    assert list(report.errors) == ["okx"]
    assert "超出本轮采集时间预算" in report.errors["okx"]
    assert len(repo.oi_snaps("okx", "BTC", 0, clock.now_ms() * 2)) == 1


async def test_klines_resume_from_the_last_stored_bar(
    venues: Venues, repo: MarketRepo, clock: ManualClock
) -> None:
    sources = Sources(rest=(venues.bybit,))
    await collect_round(sources, repo, clock, plan(), TUNING)
    first_end = floor_minute(clock.now_ms())

    await collect_round(sources, repo, clock, plan(), TUNING)  # 同一分钟内：没有新条可拉
    clock.advance(3 * MINUTE_MS)
    await collect_round(sources, repo, clock, plan(), TUNING)

    calls = venues.bybit.called("fetch_klines_1m")
    assert [(c[2], c[3]) for c in calls] == [
        (first_end - 120 * MINUTE_MS, first_end),
        (first_end, first_end + 3 * MINUTE_MS),
    ]
    assert repo.count_bars_1m("bybit", "perp", "BTC", 0, first_end * 2) == 123


async def test_long_gap_is_capped_and_left_to_backfill(
    venues: Venues, repo: MarketRepo, clock: ManualClock
) -> None:
    sources = Sources(rest=(venues.okx,))
    await collect_round(sources, repo, clock, plan(), TUNING)
    clock.advance(10 * HOUR_MS)  # 停机 10 小时，超过每轮 120 分钟的上限

    await collect_round(sources, repo, clock, plan(), TUNING)

    end = floor_minute(clock.now_ms())
    assert venues.okx.called("fetch_klines_1m")[-1][2:] == (end - 120 * MINUTE_MS, end)


async def test_htf_bars_are_refetched_only_when_a_new_bar_has_closed(
    venues: Venues, repo: MarketRepo, clock: ManualClock
) -> None:
    sources = Sources(rest=(venues.binance,))
    await collect_round(sources, repo, clock, plan(), TUNING)
    await collect_round(sources, repo, clock, plan(), TUNING)
    assert len(venues.binance.called("fetch_klines_htf")) == 3

    clock.advance(HOUR_MS)
    await collect_round(sources, repo, clock, plan(), TUNING)
    intervals = [c[1] for c in venues.binance.called("fetch_klines_htf")[3:]]
    assert "1h" in intervals
    assert "1d" not in intervals


async def test_options_and_macro_only_run_when_due(
    venues: Venues, repo: MarketRepo, clock: ManualClock
) -> None:
    report = await collect_round(
        venues.sources(), repo, clock, plan(options=False, macro=False), TUNING
    )
    assert report.errors == {}
    assert venues.deribit.calls == []
    assert venues.defillama.calls == []
    assert len(venues.hl.calls) == 1


async def test_empty_sources_is_a_noop(repo: MarketRepo, clock: ManualClock) -> None:
    report = await collect_round(Sources(), repo, clock, plan(), TUNING)
    assert (report.jobs, dict(report.errors)) == (0, {})
