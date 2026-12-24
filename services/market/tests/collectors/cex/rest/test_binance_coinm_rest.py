"""币安币本位 REST 采集器：张数 × 合约面值 → 美元，再按标记价折成币数量。"""

from __future__ import annotations

from typing import Any

import pytest
import respx

from common.clock import FixedClock
from market.collectors.cex import binance_parse_rest as bp
from market.collectors.cex.binance_coinm_rest import BinanceCoinmRestCollector
from market.collectors.cex.factory_rest import build_binance_coinm_rest
from market.config import Settings
from market.ports import Collector, FundingSource, Klines1mSource, OiSource
from netkit import HttpRequestError, ResponseFormatError

DAPI = "https://dapi.binance.com"
NOW = 1_797_658_840_000
CONTRACT = {"symbol": "BTCUSD_PERP"}


def _collector(settings: Settings) -> BinanceCoinmRestCollector:
    return build_binance_coinm_rest(settings, clock=FixedClock(NOW))


def _mock(load: Any) -> dict[str, respx.Route]:
    return {
        "oi": respx.get(f"{DAPI}/dapi/v1/openInterest", params=CONTRACT).respond(
            json=load("binance", "coinm_open_interest")
        ),
        "premium": respx.get(f"{DAPI}/dapi/v1/premiumIndex", params=CONTRACT).respond(
            json=load("binance", "coinm_premium_index")
        ),
        "info": respx.get(f"{DAPI}/dapi/v1/exchangeInfo").respond(
            json=load("binance", "coinm_exchange_info_trimmed")
        ),
    }


def test_capabilities(settings: Settings) -> None:
    collector = _collector(settings)
    assert isinstance(collector, Collector)
    assert isinstance(collector, OiSource)
    assert isinstance(collector, Klines1mSource)
    assert collector.kline_markets == frozenset({"perp"})
    assert not isinstance(collector, FundingSource)
    assert collector.venue == "binance_coinm"
    assert collector.health().source == "binance_coinm.rest"


@respx.mock
async def test_oi_converts_contracts_by_face_value(settings: Settings, load: Any) -> None:
    routes = _mock(load)
    collector = _collector(settings)
    snap = await collector.fetch_oi("BTC")
    # 7,322,758 张 × 100 美元 / 张；标记价 46944.4。
    assert snap.oi_usd == 732_275_800.0
    assert snap.oi_base == pytest.approx(732_275_800.0 / 46944.4)
    assert (snap.venue, snap.symbol, snap.ts_ms) == ("binance_coinm", "BTC", 1_797_658_794_803)
    # 合约面值只查一次。
    await collector.fetch_oi("BTC")
    assert routes["info"].call_count == 1
    assert routes["oi"].call_count == 2
    await collector.aclose()


@respx.mock
async def test_unknown_contract_is_a_format_error(settings: Settings, load: Any) -> None:
    respx.get(f"{DAPI}/dapi/v1/openInterest").respond(json=load("binance", "coinm_open_interest"))
    respx.get(f"{DAPI}/dapi/v1/premiumIndex").respond(json=load("binance", "coinm_premium_index"))
    respx.get(f"{DAPI}/dapi/v1/exchangeInfo").respond(
        json=load("binance", "coinm_exchange_info_trimmed")
    )
    with pytest.raises(ResponseFormatError, match="DOGEUSD_PERP"):
        await _collector(settings).fetch_oi("DOGE")


@respx.mock
async def test_premium_missing_contract_and_server_error(settings: Settings, load: Any) -> None:
    routes = _mock(load)
    routes["premium"].respond(json=[])
    with pytest.raises(ResponseFormatError, match="premiumIndex"):
        await _collector(settings).fetch_oi("BTC")
    routes["premium"].respond(status_code=502)
    with pytest.raises(HttpRequestError):
        await _collector(settings).fetch_oi("BTC")


@respx.mock
async def test_klines_use_the_coin_columns_not_the_contract_columns(
    settings: Settings, load: Any
) -> None:
    """第 6 / 10 列是张数，第 8 / 11 列才是币：取错了量会大几百倍。"""
    start = 1_798_137_900_000
    route = respx.get(
        f"{DAPI}/dapi/v1/klines",
        params={
            "symbol": "BTCUSD_PERP", "interval": "1m", "startTime": str(start),
            "endTime": str(start + 3 * 60_000 - 1), "limit": "1000",
        },
    ).respond(json=load("binance", "coinm_klines_1m"))  # fmt: skip
    collector = build_binance_coinm_rest(settings, clock=FixedClock(start + 10 * 60_000))
    bars = await collector.fetch_klines_1m("perp", "BTC", start, start + 3 * 60_000)
    assert route.call_count == 1
    assert [bar.open_ms for bar in bars] == [start + i * 60_000 for i in range(3)]
    first = bars[0]
    assert (first.venue, first.market, first.symbol) == ("binance_coinm", "perp", "BTC")
    assert (first.vol_base, first.buy_base) == (10.67643892, 1.99365904)
    assert first.sell_base == pytest.approx(10.67643892 - 1.99365904)
    # 张数 × 100 美元 ÷ 币数量 = 该分钟的成交均价，必须落在高低价之间
    assert first.low <= 5188 * 100 / first.vol_base <= first.high
    with pytest.raises(ValueError, match="不支持"):
        await collector.fetch_klines_1m("spot", "BTC", start, start + 60_000)


def test_short_kline_rows_are_refused() -> None:
    with pytest.raises(ResponseFormatError, match="至少"):
        bp.parse_coinm_klines_1m([[0, "1", "1", "1", "1", "5", 1, "0.1", 1, "2"]], "BTC")
