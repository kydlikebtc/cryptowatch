"""Deribit 采集器：期权链快照、合约信息缓存、DVOL，用录制的真实响应经 respx 回放。"""

from __future__ import annotations

import copy
from collections import Counter
from typing import Any

import httpx
import pytest
import respx

from common.clock import FixedClock
from market.collectors.alt import DeribitCollector, build_deribit_collector
from market.config import Settings
from market.ports import Collector, OptionsCollector
from netkit import (
    ExchangeApiError,
    HttpRequestError,
    HttpStatusError,
    ResponseFormatError,
)

BASE = "https://www.deribit.com/api/v2/public"
SUMMARY = f"{BASE}/get_book_summary_by_currency"
INSTRUMENTS = f"{BASE}/get_instruments"
DVOL = f"{BASE}/get_volatility_index_data"
NOW_MS = 1_797_658_722_000  # 与 conftest 的固定时钟一致
EXPIRY_19DEC = 1_797_667_200_000  # 2026-12-19 08:00 UTC
HOUR_MS = 3_600_000


@pytest.fixture
def summary(load_fixture: Any) -> Any:
    return load_fixture("deribit", "get_book_summary_by_currency_BTC_option")


@pytest.fixture
def instruments(load_fixture: Any) -> Any:
    return load_fixture("deribit", "get_instruments_BTC_option")


@pytest.fixture
def dvol(load_fixture: Any) -> Any:
    return load_fixture("deribit", "get_volatility_index_data_BTC_60")


@pytest.fixture
async def collector(settings: Settings, clock: FixedClock, fake_sleep: Any) -> Any:
    built = build_deribit_collector(settings, clock=clock, sleep=fake_sleep)
    yield built
    await built.aclose()


def _mock_chain(summary: Any, instruments: Any) -> tuple[respx.Route, respx.Route]:
    return (
        respx.get(SUMMARY).respond(json=summary),
        respx.get(INSTRUMENTS).respond(json=instruments),
    )


def test_implements_ports(collector: DeribitCollector) -> None:
    assert isinstance(collector, OptionsCollector)
    assert isinstance(collector, Collector)
    assert collector.venue == "deribit"
    assert collector.health().source == "deribit.rest"


@respx.mock
async def test_fetch_chain(collector: DeribitCollector, summary: Any, instruments: Any) -> None:
    s_route, i_route = _mock_chain(summary, instruments)
    chain = await collector.fetch_chain("BTC")

    assert dict(s_route.calls.last.request.url.params) == {"currency": "BTC", "kind": "option"}
    assert dict(i_route.calls.last.request.url.params) == {
        "currency": "BTC",
        "kind": "option",
        "expired": "false",
    }
    assert (chain.venue, chain.symbol, chain.ts_ms) == ("deribit", "BTC", NOW_MS)
    assert chain.index_price == 46945.75  # 各行共同的 estimated_delivery_price
    assert len(chain.quotes) == len(summary["result"]) == 234
    assert len({q.expiry_ms for q in chain.quotes}) == 12
    keys = [(q.expiry_ms, q.strike, q.kind) for q in chain.quotes]
    assert keys == sorted(keys)
    assert len(set(keys)) == len(keys)
    assert collector.health().ok is True


@respx.mock
async def test_quote_fields_and_units(
    collector: DeribitCollector, summary: Any, instruments: Any
) -> None:
    _mock_chain(summary, instruments)
    chain = await collector.fetch_chain("BTC")
    by_name = {q.instrument: q for q in chain.quotes}

    quote = by_name["BTC-29JAN27-50000-P"]
    assert quote.kind == "put"
    assert quote.strike == 50000.0
    assert quote.expiry_ms == 1_801_209_600_000  # 2027-01-29 08:00 UTC
    assert quote.contract_size == 1.0
    assert quote.oi_contracts == 3374.9
    assert quote.oi_base == 3374.9  # open_interest 本身就是 BTC 数量
    assert quote.mark_iv == 61.74  # 百分数
    assert quote.underlying_price == 47039.4  # 对应交割日期货价，不是指数价

    first = chain.quotes[0]
    assert first.expiry_ms == EXPIRY_19DEC
    assert first.expiry_ms % (24 * HOUR_MS) == 8 * HOUR_MS
    assert Counter(q.kind for q in chain.quotes)["call"] == 117
    assert all(q.mark_iv is None or 1 < q.mark_iv < 500 for q in chain.quotes)
    total_oi = sum(q.oi_base for q in chain.quotes)
    assert total_oi == pytest.approx(sum(r["open_interest"] for r in summary["result"]))


@respx.mock
async def test_instruments_are_cached(
    collector: DeribitCollector, summary: Any, instruments: Any
) -> None:
    s_route, i_route = _mock_chain(summary, instruments)
    await collector.fetch_chain("BTC")
    await collector.fetch_chain("BTC")
    assert s_route.call_count == 2
    assert i_route.call_count == 1  # get_instruments 限流更严，只在缓存缺合约时才重拉


@respx.mock
async def test_new_listing_refreshes_instruments(
    collector: DeribitCollector, summary: Any, instruments: Any
) -> None:
    held_back = instruments["result"][-1]
    stale = {**instruments, "result": instruments["result"][:-1]}
    i_route = respx.get(INSTRUMENTS).mock(
        side_effect=[httpx.Response(200, json=stale), httpx.Response(200, json=instruments)]
    )
    respx.get(SUMMARY).respond(json=summary)

    first = await collector.fetch_chain("BTC")
    assert held_back["instrument_name"] not in {q.instrument for q in first.quotes}
    assert len(first.quotes) == 233
    assert i_route.call_count == 1  # 本轮已经拉过一次，不为同一份快照再拉

    second = await collector.fetch_chain("BTC")
    assert len(second.quotes) == 234
    assert i_route.call_count == 2


@respx.mock
async def test_expired_contracts_are_dropped(
    settings: Settings, summary: Any, instruments: Any, fake_sleep: Any
) -> None:
    _mock_chain(summary, instruments)
    built = build_deribit_collector(settings, clock=FixedClock(EXPIRY_19DEC), sleep=fake_sleep)
    try:
        chain = await built.fetch_chain("BTC")
    finally:
        await built.aclose()
    assert len(chain.quotes) == 234 - 44
    assert min(q.expiry_ms for q in chain.quotes) > EXPIRY_19DEC


@respx.mock
async def test_missing_optional_numbers_become_none(
    collector: DeribitCollector, summary: Any, instruments: Any
) -> None:
    patched = copy.deepcopy(summary)
    rows = patched["result"]
    rows[0] = {**rows[0], "mark_iv": None}
    rows[1] = {**rows[1], "mark_iv": 0.0, "underlying_price": 0.0}
    rows[2] = {key: value for key, value in rows[2].items() if key != "underlying_price"}
    _mock_chain(patched, instruments)
    chain = await collector.fetch_chain("BTC")
    by_name = {q.instrument: q for q in chain.quotes}
    assert by_name[rows[0]["instrument_name"]].mark_iv is None
    assert by_name[rows[1]["instrument_name"]].mark_iv is None
    assert by_name[rows[1]["instrument_name"]].underlying_price is None
    assert by_name[rows[2]["instrument_name"]].underlying_price is None
    assert len(chain.quotes) == 234


@respx.mock
async def test_rows_without_open_interest_are_skipped(
    collector: DeribitCollector, summary: Any, instruments: Any
) -> None:
    patched = copy.deepcopy(summary)
    patched["result"][0] = {**patched["result"][0], "open_interest": None}
    patched["result"][1] = {**patched["result"][1], "open_interest": -1}
    patched["result"][2] = "garbage"
    _mock_chain(patched, instruments)
    chain = await collector.fetch_chain("BTC")
    assert len(chain.quotes) == 231


@respx.mock
async def test_contract_size_converts_oi_to_contracts(
    collector: DeribitCollector, summary: Any, instruments: Any
) -> None:
    patched = copy.deepcopy(instruments)
    patched["result"] = [{**row, "contract_size": 0.1} for row in patched["result"]]
    _mock_chain(summary, patched)
    chain = await collector.fetch_chain("BTC")
    quote = next(q for q in chain.quotes if q.instrument == "BTC-29JAN27-50000-P")
    assert quote.contract_size == 0.1
    assert quote.oi_contracts == pytest.approx(33749.0)
    assert quote.oi_base == pytest.approx(3374.9)


@respx.mock
async def test_ignores_foreign_and_malformed_instruments(
    collector: DeribitCollector, summary: Any, instruments: Any
) -> None:
    template = instruments["result"][0]
    extra = [
        {**template, "instrument_name": "ETH-19DEC26-3000-C", "base_currency": "ETH"},
        {**template, "instrument_name": "BTC-19DEC26", "kind": "future"},
        {**template, "instrument_name": "BTC-X1", "option_type": "straddle"},
        {**template, "instrument_name": "BTC-X2", "contract_size": 0},
        {**template, "instrument_name": "BTC-X3", "strike": None},
        {**template, "instrument_name": "BTC-X4", "expiration_timestamp": "soon"},
        {"instrument_name": 7},
        "garbage",
    ]
    patched = {**instruments, "result": [*instruments["result"], *extra]}
    _mock_chain(summary, patched)
    chain = await collector.fetch_chain("BTC")
    assert len(chain.quotes) == 234


@pytest.mark.parametrize(
    "mutate",
    [
        lambda s: {**s, "result": {}},
        lambda s: {"jsonrpc": "2.0"},
        lambda s: [],
        lambda s: {**s, "result": []},
        lambda s: {
            **s,
            "result": [{**r, "estimated_delivery_price": None} for r in s["result"]],
        },
    ],
)
@respx.mock
async def test_malformed_summary(
    collector: DeribitCollector, summary: Any, instruments: Any, mutate: Any
) -> None:
    _mock_chain(mutate(copy.deepcopy(summary)), instruments)
    with pytest.raises(ResponseFormatError):
        await collector.fetch_chain("BTC")


@respx.mock
async def test_no_instrument_matches_is_an_error(collector: DeribitCollector, summary: Any) -> None:
    respx.get(SUMMARY).respond(json=summary)
    respx.get(INSTRUMENTS).respond(json={"jsonrpc": "2.0", "result": []})
    with pytest.raises(ResponseFormatError, match="合约信息"):
        await collector.fetch_chain("BTC")


@respx.mock
async def test_invalid_currency_is_http_status_error(
    collector: DeribitCollector, load_fixture: Any
) -> None:
    error = load_fixture("deribit", "error_invalid_currency")
    respx.get(SUMMARY).respond(status_code=400, json=error)
    respx.get(INSTRUMENTS).respond(status_code=400, json=error)
    with pytest.raises(HttpStatusError) as excinfo:
        await collector.fetch_chain("XXX")
    assert excinfo.value.status == 400
    assert "Invalid params" in excinfo.value.body


@respx.mock
async def test_error_body_with_http_200(collector: DeribitCollector, instruments: Any) -> None:
    respx.get(SUMMARY).respond(
        json={"jsonrpc": "2.0", "error": {"code": 11050, "message": "bad_request"}}
    )
    respx.get(INSTRUMENTS).respond(json=instruments)
    with pytest.raises(ExchangeApiError, match="bad_request") as excinfo:
        await collector.fetch_chain("BTC")
    assert excinfo.value.code == "11050"


@respx.mock
async def test_too_many_requests_code_is_retried(
    collector: DeribitCollector, summary: Any, instruments: Any, fake_sleep: Any
) -> None:
    throttled = {"jsonrpc": "2.0", "error": {"code": 10028, "message": "too_many_requests"}}
    route = respx.get(SUMMARY).mock(
        side_effect=[httpx.Response(200, json=throttled), httpx.Response(200, json=summary)]
    )
    respx.get(INSTRUMENTS).respond(json=instruments)
    chain = await collector.fetch_chain("BTC")
    assert len(chain.quotes) == 234
    assert route.call_count == 2


@respx.mock
async def test_too_many_requests_exhausts_retries(
    collector: DeribitCollector, instruments: Any
) -> None:
    throttled = {"jsonrpc": "2.0", "error": {"code": 10028, "message": "too_many_requests"}}
    route = respx.get(SUMMARY).respond(json=throttled)
    respx.get(INSTRUMENTS).respond(json=instruments)
    with pytest.raises(HttpRequestError):
        await collector.fetch_chain("BTC")
    assert route.call_count == 3


@respx.mock
async def test_fetch_dvol(collector: DeribitCollector, dvol: Any) -> None:
    route = respx.get(DVOL).respond(json=dvol)
    point = await collector.fetch_dvol("BTC")
    params = dict(route.calls.last.request.url.params)
    assert params["currency"] == "BTC"
    assert params["resolution"] == "60"
    assert int(params["end_timestamp"]) == NOW_MS
    assert 0 < NOW_MS - int(params["start_timestamp"]) <= HOUR_MS
    assert (point.symbol, point.ts_ms, point.value) == ("BTC", 1_797_658_680_000, 67.32)


@respx.mock
async def test_fetch_dvol_picks_latest_candle(collector: DeribitCollector, dvol: Any) -> None:
    patched = copy.deepcopy(dvol)
    patched["result"]["data"] = [*reversed(patched["result"]["data"]), [1, 2], "x"]
    respx.get(DVOL).respond(json=patched)
    point = await collector.fetch_dvol("BTC")
    assert (point.ts_ms, point.value) == (1_797_658_680_000, 67.32)


@pytest.mark.parametrize(
    "result",
    [
        {"data": [], "continuation": None},
        {"data": "x"},
        [],
        {"data": [[1_797_658_680_000, 1, 1, 1, None]]},
        {"data": [[1_797_658_680_000, 1, 1, 1, -3.0]]},
    ],
)
@respx.mock
async def test_fetch_dvol_malformed(collector: DeribitCollector, result: Any) -> None:
    respx.get(DVOL).respond(json={"jsonrpc": "2.0", "result": result})
    with pytest.raises(ResponseFormatError):
        await collector.fetch_dvol("BTC")


@pytest.mark.parametrize("symbol", ["", "btc", "BTC_USDC", "B T"])
async def test_rejects_bad_symbol(collector: DeribitCollector, symbol: str) -> None:
    with pytest.raises(ValueError, match="symbol"):
        await collector.fetch_chain(symbol)
    with pytest.raises(ValueError, match="symbol"):
        await collector.fetch_dvol(symbol)


async def test_aclose_is_idempotent(settings: Settings, clock: FixedClock) -> None:
    built = build_deribit_collector(settings, clock=clock)
    await built.aclose()
    await built.aclose()
