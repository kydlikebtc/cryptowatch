"""Coinbase REST 采集器：录制的真实响应经 respx 回放。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
import respx

from common.clock import FixedClock
from market.collectors.cex import coinbase_parse_rest as cp
from market.collectors.cex.coinbase_rest import CoinbaseRestCollector
from market.collectors.cex.factory_rest import build_coinbase_rest
from market.collectors.cex.options_rest import DEFAULT_REST_OPTIONS
from market.config import Settings
from market.ports import BookSource, FundingSource, Klines1mSource, OiSource, PriceSource
from netkit import HttpStatusError, ResponseFormatError

PRODUCT = "https://api.exchange.coinbase.com/products/BTC-USD"
MIN = 60_000
S = 1_797_658_260_000
E = 1_797_658_620_000
NOW = 1_797_658_840_000


def _collector(settings: Settings, now_ms: int = NOW, page: int = 3) -> CoinbaseRestCollector:
    options = replace(DEFAULT_REST_OPTIONS, coinbase_candle_page=page)
    return build_coinbase_rest(settings, clock=FixedClock(now_ms), options=options)


def _ms(hour: int, minute: int, second: int) -> int:
    """2026-12-19（录制当天）某时刻的 UTC 毫秒。"""
    return int(datetime(2026, 12, 19, hour, minute, second, tzinfo=UTC).timestamp() * 1000)


def test_capabilities(settings: Settings) -> None:
    collector = _collector(settings)
    for proto in (Klines1mSource, PriceSource, BookSource):
        assert isinstance(collector, proto)
    assert not isinstance(collector, OiSource)
    assert not isinstance(collector, FundingSource)
    assert collector.venue == "coinbase"
    assert collector.kline_markets == frozenset({"spot"})
    assert collector.book_markets == frozenset({"spot"})


@respx.mock
async def test_candles_paginate_in_seconds_and_reorder_columns(
    settings: Settings, load: Any
) -> None:
    windows = [(S // 1000, S // 1000 + 120), (S // 1000 + 180, E // 1000 - 60)]
    routes = [
        respx.get(
            f"{PRODUCT}/candles", params={"granularity": "60", "start": str(lo), "end": str(hi)}
        ).respond(json=load("coinbase", f"candles_1m_page{i}"))
        for i, (lo, hi) in enumerate(windows, start=1)
    ]
    bars = await _collector(settings).fetch_klines_1m("spot", "BTC", S, E)
    assert [route.call_count for route in routes] == [1, 1]
    assert [bar.open_ms for bar in bars] == [S + i * MIN for i in range(6)]
    first = bars[0]
    assert (first.venue, first.market, first.symbol) == ("coinbase", "spot", "BTC")
    # 响应列序是 [时刻, 低, 高, 开, 收, 量]。
    assert (first.open, first.high, first.low, first.close, first.vol_base) == (
        46973.85, 46998.53, 46943.44, 46949.28, 5.88422038,
    )  # fmt: skip
    assert all(bar.low <= min(bar.open, bar.close) <= bar.high for bar in bars)
    assert first.buy_base is None


@respx.mock
async def test_unclosed_minute_is_dropped(settings: Settings, load: Any) -> None:
    now = 1_797_658_830_000  # 响应里 …800 那根还在走
    respx.get(f"{PRODUCT}/candles").respond(json=load("coinbase", "candles_1m_latest"))
    collector = _collector(settings, now, page=300)
    bars = await collector.fetch_klines_1m("spot", "BTC", 1_797_658_680_000, now + MIN)
    assert [bar.open_ms for bar in bars] == [1_797_658_680_000, 1_797_658_740_000]
    with pytest.raises(ValueError, match="不支持"):
        await collector.fetch_klines_1m("perp", "BTC", S, E)


@respx.mock
async def test_ticker_gives_spot_price_only(settings: Settings, load: Any) -> None:
    respx.get(f"{PRODUCT}/ticker").respond(json=load("coinbase", "ticker"))
    snap = await _collector(settings).fetch_prices("BTC")
    assert snap.spot_price == 46961.95
    assert (snap.mark_price, snap.index_price, snap.last_price) == (None, None, None)
    assert snap.ts_ms == _ms(5, 40, 30) + 160


@respx.mock
async def test_book_is_full_depth_and_trimmed_to_range(settings: Settings, load: Any) -> None:
    route = respx.get(f"{PRODUCT}/book", params={"level": "2"}).respond(
        json=load("coinbase", "book_level2_trimmed")
    )
    collector = _collector(settings)
    book = await collector.fetch_book("spot", "BTC", 0.1)
    assert route.called
    mid = (46961.95 + 46961.96) / 2
    assert (book.bids[0].price, book.bids[0].qty_base) == (46961.95, 0.09414799)
    assert book.asks[0].price == 46961.96
    assert 0 < len(book.bids) < 300
    assert 0 < len(book.asks) < 300
    assert book.bids[-1].price >= mid * 0.999
    assert book.asks[-1].price <= mid * 1.001
    assert (book.depth_pct, book.covered_pct) == (0.1, 0.1)  # level 2 是完整订单簿
    assert book.ts_ms == _ms(5, 40, 30) + 547
    with pytest.raises(ValueError, match="不支持"):
        await collector.fetch_book("perp", "BTC", 3.0)


@respx.mock
async def test_unknown_product_and_malformed_bodies(settings: Settings) -> None:
    unknown = "https://api.exchange.coinbase.com/products/NOPE-USD/ticker"
    respx.get(unknown).respond(status_code=404, json={"message": "NotFound"})
    respx.get(f"{PRODUCT}/ticker").respond(json={"price": "1", "time": "yesterday"})
    respx.get(f"{PRODUCT}/candles").respond(json=[[1, 2, 3]])
    respx.get(f"{PRODUCT}/book").respond(
        json={"time": "2026-12-19T05:40:30Z", "bids": [["1"]], "asks": []}
    )
    collector = _collector(settings)
    with pytest.raises(HttpStatusError) as excinfo:
        await collector.fetch_prices("NOPE")
    assert excinfo.value.status == 404
    with pytest.raises(ResponseFormatError, match="时间"):
        await collector.fetch_prices("BTC")
    with pytest.raises(ResponseFormatError, match="列"):
        await collector.fetch_klines_1m("spot", "BTC", S, E)
    with pytest.raises(ResponseFormatError, match="两列"):
        await collector.fetch_book("spot", "BTC", 3.0)
    await collector.aclose()


def test_parse_iso_ms_variants() -> None:
    expected = _ms(5, 40, 30)
    assert cp.parse_iso_ms("2026-12-19T05:40:30.160927451Z", "t") == expected + 160
    assert cp.parse_iso_ms("2026-12-19T05:40:30+00:00", "t") == expected
    assert cp.parse_iso_ms("2026-12-19T05:40:30", "t") == expected  # 不带时区按 UTC
    with pytest.raises(ResponseFormatError):
        cp.parse_iso_ms(None, "t")
