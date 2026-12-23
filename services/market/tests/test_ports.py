"""端口协议：能力拆分可用 isinstance 判断；Store 的方法清单与计算器所需的查询齐全。"""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterator

from market import ports
from market.domain import (
    FundingSnap,
    LastPrice,
    MarketKind,
    OiSnap,
    SourceHealth,
    TradeBucket,
    Venue,
)
from market.ports import (
    BookSource,
    Collector,
    FundingSource,
    HlCollector,
    Klines1mSource,
    KlinesHtfSource,
    MacroCollector,
    OiSource,
    OptionsCollector,
    PriceSource,
    PriceStream,
    RestCollector,
    Store,
    TradeStream,
)

TS = 1_797_674_400_000


class _OiOnly:
    """只支持 OI 的采集器（如币安币本位）：不实现其他能力，也不抛 NotImplementedError。"""

    venue: Venue = "binance_coinm"

    def health(self) -> SourceHealth:
        return SourceHealth("binance_coinm.rest", ok=True)

    async def aclose(self) -> None:
        return None

    async def fetch_oi(self, symbol: str) -> OiSnap:
        return OiSnap(self.venue, symbol, TS, 7_950.0, 7_950.0 * 97_412.5)


class _OiAndFunding(_OiOnly):
    venue: Venue = "okx"

    async def fetch_funding(self, symbol: str) -> FundingSnap:
        return FundingSnap(self.venue, symbol, TS, 0.0126, 8.0)


class _Stream:
    venue: Venue = "bybit"
    market: MarketKind = "perp"

    async def buckets(self, symbol: str) -> AsyncIterator[TradeBucket]:
        yield TradeBucket(self.venue, self.market, symbol, TS, 3.2, 1.1, 42, True)

    async def ticks(self, symbol: str) -> AsyncIterator[LastPrice]:
        yield LastPrice(self.venue, symbol, 97_412.5, TS)

    def health(self) -> SourceHealth:
        return SourceHealth("bybit.ws", ok=True, last_ok_ms=TS)

    async def aclose(self) -> None:
        return None


def test_capabilities_are_detected_structurally() -> None:
    coinm, okx = _OiOnly(), _OiAndFunding()
    assert isinstance(coinm, Collector)
    assert isinstance(coinm, OiSource)
    assert RestCollector is Collector
    for capability in (FundingSource, PriceSource, BookSource, Klines1mSource, KlinesHtfSource):
        assert not isinstance(coinm, capability), capability.__name__
    assert isinstance(okx, FundingSource)
    for specialised in (OptionsCollector, HlCollector, MacroCollector):
        assert not isinstance(okx, specialised), specialised.__name__


async def test_stream_protocols() -> None:
    stream = _Stream()
    assert isinstance(stream, TradeStream)
    assert isinstance(stream, PriceStream)
    assert not isinstance(_OiOnly(), TradeStream)
    buckets = [b async for b in stream.buckets("BTC")]
    ticks = [t async for t in stream.ticks("BTC")]
    assert buckets[0].complete
    assert ticks[0].price == 97_412.5
    assert await _OiAndFunding().fetch_funding("BTC") == FundingSnap("okx", "BTC", TS, 0.0126, 8.0)
    assert (await _OiOnly().fetch_oi("BTC")).oi_base == 7_950.0
    assert _OiOnly().health().ok
    await stream.aclose()
    await _OiOnly().aclose()


def _methods(protocol: type) -> set[str]:
    return {
        name
        for name, member in vars(protocol).items()
        if not name.startswith("_") and (inspect.isfunction(member) or isinstance(member, property))
    }


def test_store_offers_every_write_and_query_the_calculators_need() -> None:
    assert _methods(Store) == {
        "upsert_bars_1m", "upsert_trade_buckets", "bars_1m", "bar_1m_bounds", "count_bars_1m",
        "closes_sampled", "flow_hours", "upsert_bars_htf", "bars_htf", "insert_oi", "oi_snaps",
        "insert_funding", "funding_snaps", "insert_prices", "price_snaps", "insert_book",
        "latest_books", "save_option_chain", "latest_option_chain", "insert_dvol", "latest_dvol",
        "upsert_stablecoin_caps", "stablecoin_caps", "prune_before", "close",
    }  # fmt: skip


def test_collector_protocol_method_names() -> None:
    expected = {
        Klines1mSource: {"kline_markets", "fetch_klines_1m"},
        KlinesHtfSource: {"fetch_klines_htf"},
        OiSource: {"fetch_oi"},
        FundingSource: {"fetch_funding"},
        PriceSource: {"fetch_prices"},
        BookSource: {"book_markets", "fetch_book"},
        TradeStream: {"venue", "market", "buckets", "health", "aclose"},
        PriceStream: {"venue", "ticks", "health", "aclose"},
        OptionsCollector: {"fetch_chain", "fetch_dvol"},
        HlCollector: {"fetch_asset_ctx"},
        MacroCollector: {"fetch_stablecoin_caps"},
    }
    for protocol, names in expected.items():
        assert _methods(protocol) == names, protocol.__name__
    assert set(ports.__all__) >= {p.__name__ for p in expected}
