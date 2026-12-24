"""OKX REST 采集器：录制的真实响应经 respx 回放。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import httpx
import pytest
import respx

from common.clock import FixedClock
from market.collectors.cex import okx_parse_rest as op
from market.collectors.cex.factory_rest import build_okx_rest
from market.collectors.cex.okx_rest import OkxRestCollector
from market.collectors.cex.options_rest import DEFAULT_REST_OPTIONS
from market.config import Settings
from market.domain_p6 import TakerHour
from market.ports import BookSource, FundingSource, Klines1mSource, OiSource, PriceSource
from market.ports_p6 import TakerHourSource
from netkit import CollectorError, ExchangeApiError, HttpRequestError, ResponseFormatError

OKX = "https://www.okx.com"
CANDLES = f"{OKX}/api/v5/market/history-candles"
OI = f"{OKX}/api/v5/public/open-interest"
FUNDING = f"{OKX}/api/v5/public/funding-rate"
MARK = f"{OKX}/api/v5/public/mark-price"
INDEX = f"{OKX}/api/v5/market/index-tickers"
TICKER = f"{OKX}/api/v5/market/ticker"
INSTRUMENTS = f"{OKX}/api/v5/public/instruments"
SWAP = "BTC-USDT-SWAP"
MIN = 60_000
S = 1_797_658_260_000
E = 1_797_658_620_000
NOW = 1_797_658_840_000


def _collector(settings: Settings, now_ms: int = NOW, page: int = 3) -> OkxRestCollector:
    options = replace(DEFAULT_REST_OPTIONS, okx_candle_page=page)
    return build_okx_rest(settings, clock=FixedClock(now_ms), options=options)


def test_capabilities(settings: Settings) -> None:
    collector = _collector(settings)
    for proto in (Klines1mSource, OiSource, FundingSource, PriceSource):
        assert isinstance(collector, proto)
    assert not isinstance(collector, BookSource)
    assert collector.venue == "okx"
    assert collector.kline_markets == frozenset({"perp"})


@respx.mock
async def test_candles_paginate_with_exclusive_cursors(settings: Settings, load: Any) -> None:
    common = {"instId": SWAP, "bar": "1m", "limit": "3"}
    windows = [(S + 3 * MIN, S - 1), (E, S + 3 * MIN - 1)]  # (after, before) 都是开区间
    routes = [
        respx.get(CANDLES, params={**common, "after": str(after), "before": str(before)}).respond(
            json=load("okx", f"history_candles_1m_page{i}")
        )
        for i, (after, before) in enumerate(windows, start=1)
    ]
    bars = await _collector(settings).fetch_klines_1m("perp", "BTC", S, E)
    assert [route.call_count for route in routes] == [1, 1]
    assert [bar.open_ms for bar in bars] == [S + i * MIN for i in range(6)]
    first = bars[0]
    assert (first.venue, first.market, first.symbol) == ("okx", "perp", "BTC")
    assert (first.open, first.high, first.low, first.close) == (46996.2, 47010.8, 46961.1, 46970.5)
    # 成交量取 volCcy（币数量 62.2008），不是 vol（6220.08 张）。
    assert first.vol_base == 62.2008
    assert first.buy_base is None


@respx.mock
async def test_unconfirmed_candle_is_dropped_even_if_clock_says_closed(
    settings: Settings, load: Any
) -> None:
    respx.get(CANDLES).respond(json=load("okx", "history_candles_1m_latest"))
    late = 1_797_658_900_000  # 按时钟 …800 那根已收盘，但响应里 confirm=0
    collector = _collector(settings, late, page=100)
    bars = await collector.fetch_klines_1m("perp", "BTC", 1_797_658_740_000, late)
    assert [bar.open_ms for bar in bars] == [1_797_658_740_000]
    with pytest.raises(ValueError, match="不支持"):
        await collector.fetch_klines_1m("spot", "BTC", S, E)


@respx.mock
async def test_oi_uses_exchange_coin_and_usd_values(settings: Settings, load: Any) -> None:
    respx.get(OI, params={"instType": "SWAP", "instId": SWAP}).respond(
        json=load("okx", "open_interest")
    )
    snap = await _collector(settings).fetch_oi("BTC")
    assert snap.oi_base == pytest.approx(31582.9585)
    assert snap.oi_usd == pytest.approx(1483660008.2711056)
    assert (snap.venue, snap.symbol, snap.ts_ms) == ("okx", "BTC", 1_797_658_825_638)


@respx.mock
async def test_oi_falls_back_to_contracts_times_face_value(settings: Settings, load: Any) -> None:
    body = load("okx", "open_interest")
    body["data"][0].update(oiCcy="", oiUsd="", ts="")
    respx.get(OI).respond(json=body)
    face = respx.get(INSTRUMENTS, params={"instType": "SWAP", "instId": SWAP}).respond(
        json=load("okx", "instruments_swap")
    )
    respx.get(MARK).respond(json=load("okx", "mark_price"))
    collector = _collector(settings)
    snap = await collector.fetch_oi("BTC")
    # 3,158,295.85 张 × 0.01 BTC / 张 = 录制响应里的 oiCcy；美元按标记价 46961 折算。
    assert snap.oi_base == pytest.approx(31582.9585)
    assert snap.oi_usd == pytest.approx(31582.9585 * 46961.0)
    assert snap.ts_ms == NOW
    await collector.fetch_oi("BTC")
    assert face.call_count == 1  # 面值只查一次


@respx.mock
async def test_oi_without_any_size_is_a_format_error(settings: Settings, load: Any) -> None:
    body = load("okx", "open_interest")
    body["data"][0].update(oiCcy="", oi="")
    respx.get(OI).respond(json=body)
    respx.get(INSTRUMENTS).respond(json=load("okx", "instruments_swap"))
    with pytest.raises(ResponseFormatError, match="oiCcy"):
        await _collector(settings).fetch_oi("BTC")


@respx.mock
async def test_funding_interval_from_settlement_times(settings: Settings, load: Any) -> None:
    respx.get(FUNDING, params={"instId": SWAP}).respond(json=load("okx", "funding_rate"))
    snap = await _collector(settings).fetch_funding("BTC")
    assert snap.rate_pct == pytest.approx(0.00390945370902)
    assert snap.interval_h == 8.0
    assert snap.next_funding_ms == 1_797_667_200_000  # 本期费率在 fundingTime 结算
    assert snap.ts_ms == 1_797_658_815_607


def test_funding_parse_handles_other_intervals_and_bad_times() -> None:
    item = {"fundingRate": "0.0001", "fundingTime": "14400000", "nextFundingTime": "28800000",
            "ts": "1"}  # fmt: skip
    snap = op.parse_funding(item, "BTC")
    assert snap.interval_h == 4.0
    assert snap.rate_8h_pct == pytest.approx(0.02)
    with pytest.raises(ResponseFormatError, match="不递增"):
        op.parse_funding({**item, "nextFundingTime": "14400000"}, "BTC")
    with pytest.raises(ResponseFormatError):
        op.parse_funding({**item, "nextFundingTime": ""}, "BTC")


def test_face_value_and_oi_parse() -> None:
    assert op.contract_face_base({"ctType": "linear", "ctVal": "0.01", "ctMult": "1"}) == 0.01
    with pytest.raises(ResponseFormatError, match="线性"):
        op.contract_face_base({"ctType": "inverse", "ctVal": "100", "ctMult": "1"})
    assert op.parse_oi_base({"oiCcy": "5", "oi": "500"}, None) == 5.0
    assert op.parse_oi_base({"oiCcy": "", "oi": "500"}, None) is None
    assert op.parse_oi_base({"oiCcy": "", "oi": "500"}, 0.01) == 5.0
    assert op.parse_oi_base({"oiCcy": "", "oi": "-1"}, 0.01) is None
    with pytest.raises(ResponseFormatError, match="至少"):
        op.parse_candles_1m([["1", "2"]], "BTC")


def _mock_prices(load: Any) -> dict[str, respx.Route]:
    return {
        "mark": respx.get(MARK, params={"instType": "SWAP", "instId": SWAP}).respond(
            json=load("okx", "mark_price")
        ),
        "index": respx.get(INDEX, params={"instId": "BTC-USDT"}).respond(
            json=load("okx", "index_tickers")
        ),
        "swap": respx.get(TICKER, params={"instId": SWAP}).respond(json=load("okx", "ticker_swap")),
        "spot": respx.get(TICKER, params={"instId": "BTC-USDT"}).respond(
            json=load("okx", "ticker_spot")
        ),
    }


@respx.mock
async def test_prices_and_partial_failure(settings: Settings, load: Any) -> None:
    routes = _mock_prices(load)
    collector = _collector(settings)
    snap = await collector.fetch_prices("BTC")
    assert (snap.mark_price, snap.index_price, snap.last_price) == (46961.0, 46985.1, 46961.8)
    assert snap.spot_price is not None
    assert 46900 < snap.spot_price < 47100
    assert snap.ts_ms >= 1_797_658_827_268  # 四个端点里最新的数据时刻
    routes["index"].respond(json={"code": "51001", "data": [], "msg": "not exist"})
    routes["spot"].respond(status_code=500)
    partial = await collector.fetch_prices("BTC")
    assert (partial.index_price, partial.spot_price) == (None, None)
    assert (partial.mark_price, partial.last_price) == (46961.0, 46961.8)
    for route in routes.values():
        route.respond(status_code=500)
    with pytest.raises(CollectorError, match="全部端点"):
        await collector.fetch_prices("BTC")


@respx.mock
async def test_business_error_and_retryable_code(settings: Settings, load: Any) -> None:
    respx.get(OI, params={"instId": "NOPE-USDT-SWAP"}).respond(
        json=load("okx", "open_interest_invalid")
    )
    collector = _collector(settings)
    with pytest.raises(ExchangeApiError) as excinfo:
        await collector.fetch_oi("NOPE")
    assert excinfo.value.code == "51001"
    busy = {"code": "50011", "msg": "Too Many Requests", "data": []}
    route = respx.get(FUNDING).mock(
        side_effect=[
            httpx.Response(200, json=busy),
            httpx.Response(200, json=load("okx", "funding_rate")),
        ]
    )
    assert (await collector.fetch_funding("BTC")).interval_h == 8.0
    assert route.call_count == 2
    route.mock(return_value=httpx.Response(200, json=busy))
    with pytest.raises(HttpRequestError):
        await collector.fetch_funding("BTC")
    respx.get(OI).respond(json=[1, 2])  # 外壳不是对象
    with pytest.raises(ResponseFormatError, match="期望对象"):
        await collector.fetch_oi("BTC")


TAKER = f"{OKX}/api/v5/rubik/stat/taker-volume-contract"
HOUR = 60 * MIN
H0 = 1_798_120_800_000  # 录制里最早的一小时


@respx.mock
async def test_taker_hours_put_sells_first_and_drop_the_running_hour(
    settings: Settings, load: Any
) -> None:
    route = respx.get(
        TAKER,
        params={
            "instId": SWAP, "period": "1H", "unit": "0", "begin": str(H0 - 1),
            "end": str(H0 + 5 * HOUR), "limit": "100",
        },
    ).respond(json=load("okx", "taker_volume_1h"))  # fmt: skip
    now = H0 + 4 * HOUR + 2 * MIN  # 第 4 小时刚结束两分钟：交易所还没定稿
    collector = build_okx_rest(settings, clock=FixedClock(now))
    assert isinstance(collector, TakerHourSource)

    hours = await collector.fetch_taker_hours("BTC", H0, H0 + 5 * HOUR)

    assert route.call_count == 1
    assert [hour.open_ms for hour in hours] == [H0 + i * HOUR for i in range(3)]
    assert hours[0] == TakerHour(
        "okx", "perp", "BTC", H0, buy_base=8795.744799999999973, sell_base=7943.838499999999777
    )


@respx.mock
async def test_taker_hours_paginate_and_skip_empty_windows(settings: Settings, load: Any) -> None:
    route = respx.get(TAKER).respond(json=load("okx", "taker_volume_1h"))
    options = replace(DEFAULT_REST_OPTIONS, okx_taker_page=2)
    collector = build_okx_rest(settings, clock=FixedClock(H0 + 9 * HOUR), options=options)
    hours = await collector.fetch_taker_hours("BTC", H0, H0 + 4 * HOUR)
    assert route.call_count == 2
    assert [hour.open_ms for hour in hours] == [H0 + i * HOUR for i in range(4)]
    assert await collector.fetch_taker_hours("BTC", H0, H0) == ()
    assert route.call_count == 2


def test_malformed_taker_rows_are_refused() -> None:
    for bad in ([["1", "2"]], [["x", "1", "2"]], [["1", "-1", "2"]], ["nope"]):
        with pytest.raises(ResponseFormatError):
            op.parse_taker_hours(bad, "BTC", H0)
