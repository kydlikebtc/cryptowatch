"""Bybit REST 采集器：录制的真实响应经 respx 回放。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import httpx
import pytest
import respx

from common.clock import FixedClock
from market.collectors.cex import bybit_parse_rest as yp
from market.collectors.cex.bybit_rest import BybitRestCollector
from market.collectors.cex.factory_rest import build_bybit_rest
from market.collectors.cex.options_rest import DEFAULT_REST_OPTIONS
from market.config import Settings
from market.ports import (
    BookSource,
    FundingSource,
    Klines1mSource,
    KlinesHtfSource,
    OiSource,
    PriceSource,
)
from netkit import CollectorError, ExchangeApiError, HttpRequestError, ResponseFormatError

BYBIT = "https://api.bybit.com"
KLINE = f"{BYBIT}/v5/market/kline"
TICKERS = f"{BYBIT}/v5/market/tickers"
MIN = 60_000
S = 1_797_658_260_000
E = 1_797_658_620_000
NOW = 1_797_658_840_000
LINEAR = {"category": "linear", "symbol": "BTCUSDT"}
SPOT = {"category": "spot", "symbol": "BTCUSDT"}


def _collector(settings: Settings, now_ms: int = NOW, page: int = 3) -> BybitRestCollector:
    options = replace(DEFAULT_REST_OPTIONS, bybit_kline_page=page)
    return build_bybit_rest(settings, clock=FixedClock(now_ms), options=options)


def _fallbacks(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """单边字段缺失、退回双边值 ÷ 2 的日志：`(缺的字段, 退回用的字段)`，按出现顺序。"""
    records = [r for r in caplog.records if r.getMessage() == "oi_single_side_missing"]
    contexts = [getattr(record, "ctx", {}) for record in records]
    return [(ctx["missing"], ctx["fallback"]) for ctx in contexts]


def test_capabilities(settings: Settings) -> None:
    collector = _collector(settings)
    for proto in (Klines1mSource, OiSource, FundingSource, PriceSource):
        assert isinstance(collector, proto)
    assert not isinstance(collector, BookSource)
    assert not isinstance(collector, KlinesHtfSource)
    assert collector.kline_markets == {"perp"}
    assert collector.health().source == "bybit.rest"


@respx.mock
async def test_klines_paginate_by_inclusive_windows(settings: Settings, load: Any) -> None:
    common = {**LINEAR, "interval": "1", "limit": "3"}
    windows = [(S, S + 2 * MIN), (S + 3 * MIN, E - MIN)]
    routes = [
        respx.get(KLINE, params={**common, "start": str(lo), "end": str(hi)}).respond(
            json=load("bybit", f"kline_1m_page{i}")
        )
        for i, (lo, hi) in enumerate(windows, start=1)
    ]
    bars = await _collector(settings).fetch_klines_1m("perp", "BTC", S, E)
    assert [route.call_count for route in routes] == [1, 1]
    assert [bar.open_ms for bar in bars] == [S + i * MIN for i in range(6)]
    first = bars[0]
    assert (first.venue, first.market, first.symbol) == ("bybit", "perp", "BTC")
    assert (first.open, first.high, first.low, first.close, first.vol_base) == (
        47003.4, 47015.5, 46969.5, 46978.9, 26.632,
    )  # fmt: skip
    assert all(bar.buy_base is None and bar.sell_base is None for bar in bars)


@respx.mock
async def test_unclosed_minute_is_dropped(settings: Settings, load: Any) -> None:
    # 录制时刻 …822 秒：响应里 …800 那根还在走。
    now = 1_797_658_822_329
    respx.get(KLINE).respond(json=load("bybit", "kline_1m_latest"))
    collector = _collector(settings, now, page=1000)
    bars = await collector.fetch_klines_1m("perp", "BTC", 1_797_658_740_000, now + MIN)
    assert [bar.open_ms for bar in bars] == [1_797_658_740_000]
    with pytest.raises(ValueError, match="不支持"):
        await collector.fetch_klines_1m("spot", "BTC", S, E)


@respx.mock
async def test_oi_and_funding_come_from_the_linear_ticker(
    settings: Settings, load: Any, caplog: pytest.LogCaptureFixture
) -> None:
    body = load("bybit", "tickers_linear")
    route = respx.get(TICKERS, params=LINEAR).respond(json=body)
    collector = _collector(settings)
    oi = await collector.fetch_oi("BTC")
    # 取单边字段；同一条响应里的 openInterest（66909.635）是多空两侧之和，恰为两倍
    assert (oi.oi_base, oi.oi_usd, oi.ts_ms) == (33454.818, 1571473165.91, 1_797_658_823_320)
    both_sides = float(body["result"]["list"][0]["openInterest"])
    assert oi.oi_base * 2 == pytest.approx(both_sides, abs=0.002)  # 差在最小下单单位的舍入
    assert _fallbacks(caplog) == []
    assert oi.oi_usd / oi.oi_base == pytest.approx(46973.0, rel=1e-4)  # ≈ 标记价
    funding = await collector.fetch_funding("BTC")
    assert funding.rate_pct == pytest.approx(0.01)
    assert (funding.interval_h, funding.next_funding_ms) == (8.0, 1_797_667_200_000)
    assert funding.rate_8h_pct == pytest.approx(0.01)
    assert route.call_count == 2


@respx.mock
async def test_prices(settings: Settings, load: Any) -> None:
    respx.get(TICKERS, params=LINEAR).respond(json=load("bybit", "tickers_linear"))
    spot = respx.get(TICKERS, params=SPOT).respond(json=load("bybit", "tickers_spot"))
    collector = _collector(settings)
    snap = await collector.fetch_prices("BTC")
    assert (snap.mark_price, snap.index_price, snap.last_price) == (46973.0, 46986.02, 46966.0)
    assert snap.spot_price == 47154.7
    assert snap.ts_ms == 1_797_658_823_320
    spot.respond(status_code=500)
    partial = await collector.fetch_prices("BTC")
    assert partial.spot_price is None
    assert partial.mark_price == 46973.0


@respx.mock
async def test_prices_spot_only_and_total_failure(settings: Settings, load: Any) -> None:
    linear = respx.get(TICKERS, params=LINEAR).respond(status_code=500)
    spot = respx.get(TICKERS, params=SPOT).respond(json=load("bybit", "tickers_spot"))
    collector = _collector(settings)
    snap = await collector.fetch_prices("BTC")
    assert (snap.mark_price, snap.last_price, snap.spot_price) == (None, None, 47154.7)
    assert snap.ts_ms == 1_797_659_170_517
    spot.respond(status_code=500)
    with pytest.raises(CollectorError, match="全部端点"):
        await collector.fetch_prices("BTC")
    assert linear.called


@respx.mock
@pytest.mark.parametrize("code", [10000, 10016])  # 服务端超时、服务内部错误
async def test_server_side_errors_are_retried(settings: Settings, load: Any, code: int) -> None:
    broken = {"retCode": code, "retMsg": "svc error: Get kline failed", "result": {}, "time": 1}
    route = respx.get(TICKERS, params=LINEAR).mock(
        side_effect=[
            httpx.Response(200, json=broken),
            httpx.Response(200, json=load("bybit", "tickers_linear")),
        ]
    )
    assert (await _collector(settings).fetch_oi("BTC")).oi_base == 33454.818
    assert route.call_count == 2


@respx.mock
async def test_business_error_and_retryable_code(settings: Settings, load: Any) -> None:
    respx.get(TICKERS, params={"category": "linear", "symbol": "NOPEUSDT"}).respond(
        json=load("bybit", "tickers_invalid_symbol")
    )
    collector = _collector(settings)
    with pytest.raises(ExchangeApiError) as excinfo:
        await collector.fetch_oi("NOPE")
    assert excinfo.value.code == "10001"
    busy = {"retCode": 10006, "retMsg": "Too many visits!", "result": {}, "time": 1}
    route = respx.get(TICKERS, params=LINEAR).mock(
        side_effect=[
            httpx.Response(200, json=busy),
            httpx.Response(200, json=load("bybit", "tickers_linear")),
        ]
    )
    assert (await collector.fetch_oi("BTC")).oi_base == 33454.818
    assert route.call_count == 2
    route.mock(return_value=httpx.Response(200, json=busy))
    with pytest.raises(HttpRequestError):
        await collector.fetch_oi("BTC")


@pytest.mark.parametrize(
    ("fields", "expected", "fallbacks"),
    [
        (  # 单边字段齐全：双边值再离谱也不看
            {"singleOpenInterest": "5", "singleOpenInterestValue": "250",
             "openInterest": "999", "openInterestValue": "99999"},
            (5.0, 250.0), [],
        ),
        (  # 旧格式的响应只有双边值：各除以 2，两处都记日志
            {"openInterest": "10", "openInterestValue": "500"},
            (5.0, 250.0),
            [("singleOpenInterest", "openInterest"),
             ("singleOpenInterestValue", "openInterestValue")],
        ),
        (  # 只缺一项：只有那一项退回
            {"singleOpenInterest": "5", "singleOpenInterestValue": "", "openInterest": "10",
             "openInterestValue": "500"},
            (5.0, 250.0), [("singleOpenInterestValue", "openInterestValue")],
        ),
        (  # 两个美元值都没有：单边币数量 × 标记价
            {"singleOpenInterest": "5", "openInterest": "10"}, (5.0, 250.0), [],
        ),
        (  # 只剩双边币数量：先折成单边再乘标记价
            {"openInterest": "10"}, (5.0, 250.0), [("singleOpenInterest", "openInterest")],
        ),
    ],
)  # fmt: skip
def test_oi_is_always_single_sided(
    fields: dict[str, str], expected: tuple[float, float], fallbacks: list[tuple[str, str]],
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """单边字段缺失时退回双边值 ÷ 2 并记日志，绝不把双边值原样当成单边。"""
    oi = yp.parse_oi({**fields, "markPrice": "50"}, "BTC", 1)
    assert (oi.oi_base, oi.oi_usd) == expected
    assert _fallbacks(caplog) == fallbacks


def test_parse_edge_cases() -> None:
    item = {"markPrice": "50", "fundingRate": "0.0001",
            "fundingIntervalHour": "4", "nextFundingTime": "0"}  # fmt: skip
    with pytest.raises(ResponseFormatError, match="openInterest"):  # 单边、双边都没有
        yp.parse_oi(item, "BTC", 1)
    funding = yp.parse_funding(item, "BTC", 1)
    assert (funding.interval_h, funding.next_funding_ms) == (4.0, None)
    assert funding.rate_8h_pct == pytest.approx(0.02)
    assert yp.ticker_price({"markPrice": ""}, "markPrice") is None
    assert yp.ticker_price({"markPrice": "0"}, "markPrice") is None
    for bad in (
        {"openInterest": "-1", "openInterestValue": "1"},
        {"singleOpenInterest": "1", "singleOpenInterestValue": "-1"},
    ):
        with pytest.raises(ResponseFormatError, match="为负"):
            yp.parse_oi(bad, "BTC", 1)
    with pytest.raises(ResponseFormatError):
        yp.parse_funding({"fundingRate": "0.1", "fundingIntervalHour": ""}, "BTC", 1)
    with pytest.raises(ResponseFormatError, match="至少"):
        yp.parse_klines_1m({"list": [["1", "2"]]}, "BTC")
    with pytest.raises(ResponseFormatError, match="空数组"):
        yp.ticker_item({"list": []}, "bybit tickers")
