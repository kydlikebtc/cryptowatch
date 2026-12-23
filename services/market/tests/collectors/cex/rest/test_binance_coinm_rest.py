"""币安币本位 REST 采集器：张数 × 合约面值 → 美元，再按标记价折成币数量。"""

from __future__ import annotations

from typing import Any

import pytest
import respx

from common.clock import FixedClock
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


def test_only_implements_oi(settings: Settings) -> None:
    collector = _collector(settings)
    assert isinstance(collector, Collector)
    assert isinstance(collector, OiSource)
    assert not isinstance(collector, Klines1mSource)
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
