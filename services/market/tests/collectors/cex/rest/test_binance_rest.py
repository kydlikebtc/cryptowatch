"""币安现货 + U 本位 REST 采集器：录制的真实响应经 respx 回放。"""

from __future__ import annotations

import itertools
from dataclasses import replace
from typing import Any

import httpx
import pytest
import respx

from common.clock import FixedClock
from market.collectors.cex import binance_parse_rest as bp
from market.collectors.cex.binance_rest import BinanceRestCollector
from market.collectors.cex.factory_rest import build_binance_rest
from market.collectors.cex.options_rest import DEFAULT_REST_OPTIONS
from market.config import Settings
from market.ports import (
    BookSource,
    Collector,
    FundingSource,
    Klines1mSource,
    KlinesHtfSource,
    OiSource,
    PriceSource,
)
from netkit import CollectorError, HttpStatusError, ResponseFormatError

SPOT = "https://api.binance.com"
FAPI = "https://fapi.binance.com"
MIN = 60_000
S = 1_797_658_260_000  # 录制的 6 根 1m 条：[S, E)
E = 1_797_658_620_000
NOW = 1_797_658_840_000  # 录制完成后的时刻
PAGED = replace(DEFAULT_REST_OPTIONS, binance_spot_kline_page=3, binance_perp_kline_page=3)


def _collector(settings: Settings, now_ms: int = NOW, **options: Any) -> BinanceRestCollector:
    opts = replace(PAGED, **options)
    return build_binance_rest(settings, clock=FixedClock(now_ms), options=opts)


def _kline_pages(base: str, path: str, load: Any, prefix: str) -> list[respx.Route]:
    common = {"symbol": "BTCUSDT", "interval": "1m", "limit": "3"}
    windows = [(S, S + 3 * MIN - 1), (S + 3 * MIN, E - 1)]
    return [
        respx.get(
            f"{base}{path}", params={**common, "startTime": str(lo), "endTime": str(hi)}
        ).respond(json=load("binance", f"{prefix}_klines_1m_page{i}"))
        for i, (lo, hi) in enumerate(windows, start=1)
    ]


def test_implements_expected_capabilities(settings: Settings) -> None:
    collector = _collector(settings)
    for proto in (Collector, Klines1mSource, KlinesHtfSource, OiSource, FundingSource,
                  PriceSource, BookSource):  # fmt: skip
        assert isinstance(collector, proto)
    assert collector.venue == "binance"
    assert collector.kline_markets == {"spot", "perp", "mark"}
    assert collector.book_markets == {"spot"}


@respx.mock
async def test_spot_klines_paginate_and_carry_taker_buy(settings: Settings, load: Any) -> None:
    routes = _kline_pages(SPOT, "/api/v3/klines", load, "spot")
    collector = _collector(settings)
    bars = await collector.fetch_klines_1m("spot", "BTC", S, E)
    await collector.aclose()
    assert [route.call_count for route in routes] == [1, 1]
    assert [bar.open_ms for bar in bars] == [S + i * MIN for i in range(6)]
    first = bars[0]
    assert (first.venue, first.market, first.symbol) == ("binance", "spot", "BTC")
    assert (first.open, first.high, first.low, first.close) == (
        47018.69, 47030.40, 46988.89, 46992.95,
    )  # fmt: skip
    assert first.vol_base == 6.24837
    assert first.buy_base == 4.44912
    assert first.sell_base == pytest.approx(6.24837 - 4.44912)
    assert all(bar.buy_base is not None and bar.sell_base is not None for bar in bars)


@respx.mock
async def test_perp_klines_paginate(settings: Settings, load: Any) -> None:
    routes = _kline_pages(FAPI, "/fapi/v1/klines", load, "perp")
    collector = _collector(settings)
    bars = await collector.fetch_klines_1m("perp", "BTC", S, E)
    assert [route.call_count for route in routes] == [1, 1]
    assert len(bars) == 6
    assert bars[0].market == "perp"
    assert (bars[0].open, bars[0].vol_base, bars[0].buy_base) == (46996.40, 115.057, 80.695)
    assert bars == sorted(bars, key=lambda bar: bar.open_ms)


@respx.mock
async def test_minute_that_just_ended_on_the_local_clock_is_left_for_the_next_round(
    settings: Settings, load: Any
) -> None:
    """U-5：本地 12:01:00.100 发请求时 12:00 那根可能还没在交易所收盘——不请求、不入库。"""
    last_closed_open = 1_797_658_680_000
    now = last_closed_open + 2 * MIN + 100  # …740 那根按本机时钟刚「收盘」100 毫秒
    route = respx.get(f"{SPOT}/api/v3/klines").respond(
        json=load("binance", "spot_klines_1m_latest")
    )
    collector = _collector(settings, now, binance_spot_kline_page=1000)
    bars = await collector.fetch_klines_1m("spot", "BTC", 1_797_658_620_000, now + 5 * MIN)
    assert [bar.open_ms for bar in bars] == [1_797_658_620_000, last_closed_open]
    assert route.calls.last.request.url.params["endTime"] == str(last_closed_open + MIN - 1)


@respx.mock
async def test_mark_price_klines_have_prices_but_no_volume_or_flow(
    settings: Settings, load: Any
) -> None:
    """M-1：标记价 1m K 线（基差历史用），录制的真实响应；成交量列恒为 "0"、没有买卖量。"""
    start = 1_797_662_400_000
    route = respx.get(
        f"{FAPI}/fapi/v1/markPriceKlines",
        params={"symbol": "BTCUSDT", "interval": "1m", "startTime": str(start),
                "endTime": str(start + 5 * MIN - 1), "limit": "1000"},
    ).respond(json=load("binance", "mark_klines_1m"))  # fmt: skip
    collector = _collector(settings, start + 6 * MIN, binance_perp_kline_page=1000)
    bars = await collector.fetch_klines_1m("mark", "BTC", start, start + 5 * MIN)
    assert route.call_count == 1
    assert [bar.open_ms for bar in bars] == [start + i * MIN for i in range(5)]
    assert {(bar.venue, bar.market, bar.symbol) for bar in bars} == {("binance", "mark", "BTC")}
    assert (bars[0].open, bars[0].close) == (47008.85261594, 47002.5)
    assert bars[-1].close == 47047.7
    assert all(bar.vol_base == 0 and bar.buy_base is None and bar.sell_base is None for bar in bars)


@respx.mock
async def test_unclosed_minute_is_never_requested_nor_returned(
    settings: Settings, load: Any
) -> None:
    # 录制时刻 …798 秒：…740 那根还没收盘，但交易所照样返回了它。
    now = 1_797_658_798_000
    last_closed_open = 1_797_658_680_000
    route = respx.get(f"{SPOT}/api/v3/klines").respond(
        json=load("binance", "spot_klines_1m_latest")
    )
    collector = _collector(settings, now, binance_spot_kline_page=1000)
    bars = await collector.fetch_klines_1m("spot", "BTC", 1_797_658_620_000, now + 5 * MIN)
    assert [bar.open_ms for bar in bars] == [1_797_658_620_000, last_closed_open]
    assert route.calls.last.request.url.params["endTime"] == str(last_closed_open + MIN - 1)


@respx.mock
async def test_empty_range_and_unsupported_market(settings: Settings) -> None:
    collector = _collector(settings)
    assert await collector.fetch_klines_1m("perp", "BTC", E, S) == []
    assert await collector.fetch_klines_1m("perp", "BTC", NOW, NOW + MIN) == []
    with pytest.raises(ValueError, match="不支持"):
        await collector.fetch_book("perp", "BTC", 3.0)
    with pytest.raises(ValueError, match="limit"):
        await collector.fetch_klines_htf("perp", "BTC", "1d", 0)


@respx.mock
@pytest.mark.parametrize(("interval", "step"), [("1h", 3_600_000), ("4h", 14_400_000),
                                                ("1d", 86_400_000)])  # fmt: skip
async def test_htf_klines_drop_the_unclosed_bar(
    settings: Settings, load: Any, interval: Any, step: int
) -> None:
    route = respx.get(
        f"{FAPI}/fapi/v1/klines", params={"symbol": "BTCUSDT", "interval": interval, "limit": "4"}
    ).respond(json=load("binance", f"perp_klines_{interval}"))
    bars = await _collector(settings).fetch_klines_htf("perp", "BTC", interval, 3)
    assert route.called
    assert len(bars) == 3
    assert all(bar.interval == interval and bar.venue == "binance" for bar in bars)
    assert [b.open_ms - a.open_ms for a, b in itertools.pairwise(bars)] == [step, step]
    assert bars[-1].open_ms + step <= NOW  # 最后一根已收盘
    assert bars[-1].open_ms + 2 * step > NOW  # 且就是最近的那根


@respx.mock
async def test_htf_daily_values(settings: Settings, load: Any) -> None:
    respx.get(f"{FAPI}/fapi/v1/klines").respond(json=load("binance", "perp_klines_1d"))
    bars = await _collector(settings).fetch_klines_htf("perp", "BTC", "1d", 2)
    assert [bar.open_ms for bar in bars] == [1_797_465_600_000, 1_797_552_000_000]
    assert (bars[-1].open, bars[-1].close, bars[-1].vol_base) == (44820.20, 45715.60, 300440.027)


def _mock_premium(load: Any) -> respx.Route:
    return respx.get(f"{FAPI}/fapi/v1/premiumIndex", params={"symbol": "BTCUSDT"}).respond(
        json=load("binance", "perp_premium_index")
    )


@respx.mock
async def test_oi_is_base_coin_times_mark_price(settings: Settings, load: Any) -> None:
    respx.get(f"{FAPI}/fapi/v1/openInterest", params={"symbol": "BTCUSDT"}).respond(
        json=load("binance", "perp_open_interest")
    )
    _mock_premium(load)
    snap = await _collector(settings).fetch_oi("BTC")
    assert (snap.venue, snap.symbol, snap.ts_ms) == ("binance", "BTC", 1_797_658_799_940)
    assert snap.oi_base == 114929.227
    assert snap.oi_usd == pytest.approx(114929.227 * 46992.30)


@respx.mock
async def test_funding_uses_funding_info_interval(settings: Settings, load: Any) -> None:
    _mock_premium(load)
    respx.get(f"{FAPI}/fapi/v1/fundingInfo").respond(
        json=load("binance", "perp_funding_info_trimmed")
    )
    snap = await _collector(settings).fetch_funding("BTC")
    assert snap.rate_pct == pytest.approx(0.008226)
    assert snap.interval_h == 8.0
    assert snap.rate_8h_pct == pytest.approx(0.008226)
    assert (snap.ts_ms, snap.next_funding_ms) == (1_797_658_804_000, 1_797_667_200_000)


@respx.mock
@pytest.mark.parametrize("info_status", [200, 500])
async def test_funding_interval_falls_back_to_default(
    settings: Settings, load: Any, info_status: int
) -> None:
    # fundingInfo 没列出该合约（这里给空表）或整个端点失败：用配置的默认间隔，费率照常返回。
    _mock_premium(load)
    respx.get(f"{FAPI}/fapi/v1/fundingInfo").respond(status_code=info_status, json=[])
    snap = await _collector(settings, binance_default_funding_interval_h=4.0).fetch_funding("BTC")
    assert snap.interval_h == 4.0
    assert snap.rate_8h_pct == pytest.approx(0.008226 * 2)


def test_funding_interval_parse(load: Any) -> None:
    info = load("binance", "perp_funding_info_trimmed")
    assert bp.funding_interval_h(info, "LPTUSDT") == 4.0
    assert bp.funding_interval_h(info, "BTCUSDT") == 8.0
    assert bp.funding_interval_h(info, "NOPEUSDT") is None
    assert bp.funding_interval_h([{"symbol": "X", "fundingIntervalHours": 0}], "X") is None


@respx.mock
async def test_funding_without_rate_is_a_format_error(settings: Settings, load: Any) -> None:
    body = {**load("binance", "perp_premium_index"), "lastFundingRate": ""}
    respx.get(f"{FAPI}/fapi/v1/premiumIndex").respond(json=body)
    respx.get(f"{FAPI}/fapi/v1/fundingInfo").respond(json=[])
    with pytest.raises(ResponseFormatError, match="lastFundingRate"):
        await _collector(settings).fetch_funding("BTC")


def _mock_tickers(load: Any, *, spot_status: int = 200) -> None:
    respx.get(f"{FAPI}/fapi/v2/ticker/price", params={"symbol": "BTCUSDT"}).respond(
        json=load("binance", "perp_ticker_price")
    )
    respx.get(f"{SPOT}/api/v3/ticker/price", params={"symbol": "BTCUSDT"}).respond(
        status_code=spot_status, json=load("binance", "spot_ticker_price")
    )


@respx.mock
async def test_prices_fill_all_four(settings: Settings, load: Any) -> None:
    _mock_premium(load)
    _mock_tickers(load)
    snap = await _collector(settings).fetch_prices("BTC")
    assert (snap.mark_price, snap.index_price) == (46992.30, 47004.83326087)
    assert (snap.last_price, snap.spot_price) == (46983.10, 47010.21)
    assert snap.ts_ms == 1_797_658_804_000


@respx.mock
async def test_prices_keep_partial_result_when_one_part_fails(
    settings: Settings, load: Any
) -> None:
    respx.get(f"{FAPI}/fapi/v1/premiumIndex").respond(status_code=503)
    _mock_tickers(load, spot_status=500)
    snap = await _collector(settings).fetch_prices("BTC")
    assert (snap.mark_price, snap.index_price, snap.spot_price) == (None, None, None)
    assert snap.last_price == 46983.10
    assert snap.ts_ms == NOW  # 没有交易所时刻时用取数时刻


@respx.mock
async def test_prices_fail_when_every_part_fails(settings: Settings) -> None:
    respx.get(url__regex=r".*").respond(status_code=500)
    with pytest.raises(CollectorError, match="全部端点"):
        await _collector(settings).fetch_prices("BTC")


@respx.mock
async def test_book_full_coverage_when_exchange_returned_whole_side(
    settings: Settings, load: Any
) -> None:
    route = respx.get(
        f"{SPOT}/api/v3/depth", params={"symbol": "BTCUSDT", "limit": "5000"}
    ).respond(json=load("binance", "spot_depth_trimmed"))
    book = await _collector(settings).fetch_book("spot", "BTC", 0.05)
    assert route.called
    mid = (47010.21 + 47010.22) / 2
    assert (book.venue, book.market, book.symbol, book.ts_ms) == ("binance", "spot", "BTC", NOW)
    assert book.bids[0].price == 47010.21
    assert book.bids[0].qty_base == 2.49173
    assert book.asks[0].price == 47010.22
    assert [lvl.price for lvl in book.bids] == sorted(
        (lvl.price for lvl in book.bids), reverse=True
    )
    assert [lvl.price for lvl in book.asks] == sorted(lvl.price for lvl in book.asks)
    assert book.bids[-1].price >= mid * (1 - 0.0005) > 46958.10  # 夹具的最远买价被截掉了
    assert book.asks[-1].price <= mid * (1 + 0.0005)
    assert (book.depth_pct, book.covered_pct) == (0.05, 0.05)


@respx.mock
async def test_book_reports_real_coverage_when_capped_by_limit(
    settings: Settings, load: Any
) -> None:
    # 夹具每侧正好 300 档：把请求档数设成 300，等于「被档数上限截断」。
    respx.get(f"{SPOT}/api/v3/depth", params={"limit": "300"}).respond(
        json=load("binance", "spot_depth_trimmed")
    )
    book = await _collector(settings, binance_depth_limit=300).fetch_book("spot", "BTC", 3.0)
    mid = (47010.21 + 47010.22) / 2
    assert len(book.bids) == 300
    assert len(book.asks) == 300
    assert book.covered_pct == pytest.approx((mid - 46958.10) / mid * 100)
    assert book.covered_pct < 3.0


@respx.mock
async def test_invalid_symbol_and_malformed_bodies(settings: Settings) -> None:
    respx.get(f"{FAPI}/fapi/v1/openInterest").respond(
        status_code=400, json={"code": -1121, "msg": "Invalid symbol."}
    )
    respx.get(f"{FAPI}/fapi/v1/premiumIndex", params={"symbol": "NOPEUSDT"}).respond(
        json={"time": 1, "markPrice": "1", "indexPrice": "1"}
    )
    respx.get(f"{FAPI}/fapi/v1/premiumIndex").respond(json={"markPrice": "1", "indexPrice": "1"})
    respx.get(f"{FAPI}/fapi/v1/klines").respond(json=[[S, "1", "2"]])
    respx.get(f"{SPOT}/api/v3/depth").respond(json={"bids": [["1"]], "asks": []})
    collector = _collector(settings)
    with pytest.raises(HttpStatusError) as excinfo:
        await collector.fetch_oi("NOPE")
    assert excinfo.value.status == 400
    with pytest.raises(ResponseFormatError):
        await collector.fetch_funding("BTC")
    with pytest.raises(ResponseFormatError, match="至少"):
        await collector.fetch_klines_1m("perp", "BTC", S, E)
    with pytest.raises(ResponseFormatError):
        await collector.fetch_klines_htf("perp", "BTC", "1h", 2)
    with pytest.raises(ResponseFormatError, match="两列"):
        await collector.fetch_book("spot", "BTC", 3.0)


def test_parse_guards() -> None:
    with pytest.raises(ResponseFormatError, match="为负"):
        bp.parse_open_interest({"openInterest": "-1"}, "x")
    assert bp.parse_open_interest({"openInterest": "5"}, "x") == (5.0, None)
    delivery = bp.parse_premium_index(
        {"time": 1, "markPrice": "2", "indexPrice": "3", "nextFundingTime": 0}, "x"
    )
    assert delivery.funding_rate_pct is None
    assert delivery.next_funding_ms is None


@pytest.mark.parametrize(("limit", "weight"), [(1, 1), (99, 1), (100, 2), (499, 2), (500, 5),
                                               (1000, 5), (1001, 10), (1500, 10)])  # fmt: skip
def test_perp_kline_weight(limit: int, weight: int) -> None:
    assert bp.perp_kline_weight(limit) == weight


@pytest.mark.parametrize(("limit", "weight"), [(100, 5), (101, 25), (500, 25), (1000, 50),
                                               (5000, 250)])  # fmt: skip
def test_depth_weight(limit: int, weight: int) -> None:
    assert bp.depth_weight(limit) == weight


@respx.mock
async def test_health_tracks_requests(settings: Settings, load: Any) -> None:
    collector = _collector(settings)
    before = collector.health()
    assert (before.source, before.ok) == ("binance.rest", False)
    _mock_premium(load)
    respx.get(f"{FAPI}/fapi/v1/fundingInfo").respond(json=[])
    await collector.fetch_funding("BTC")
    after = collector.health()
    assert after.ok
    assert after.last_ok_ms == NOW
    await collector.aclose()
    await collector.aclose()


async def test_default_client_is_built_from_settings(settings: Settings) -> None:
    collector = build_binance_rest(settings)
    assert isinstance(collector, BinanceRestCollector)
    await collector.aclose()


@respx.mock
async def test_transport_error_surfaces_as_collector_error(settings: Settings) -> None:
    respx.get(f"{FAPI}/fapi/v1/openInterest").mock(side_effect=httpx.ConnectError("x"))
    respx.get(f"{FAPI}/fapi/v1/premiumIndex").mock(side_effect=httpx.ConnectError("x"))
    with pytest.raises(CollectorError):
        await _collector(settings).fetch_oi("BTC")
