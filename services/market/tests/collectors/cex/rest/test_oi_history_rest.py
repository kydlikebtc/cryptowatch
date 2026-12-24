"""OI 历史：四所接口的单位换算、时刻语义、翻页、保留期与口径，录制的真实响应经 respx 回放。

录制窗口是同一个半小时（5 分钟粒度六个点），所以也能横向比较各所的时刻是否对齐。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
import respx

from common.clock import FixedClock
from market.collectors.cex.binance_coinm_rest import BinanceCoinmRestCollector
from market.collectors.cex.binance_rest import BinanceRestCollector
from market.collectors.cex.bybit_rest import BybitRestCollector
from market.collectors.cex.factory_rest import (
    build_binance_coinm_rest,
    build_binance_rest,
    build_bybit_rest,
    build_coinbase_rest,
    build_okx_rest,
)
from market.collectors.cex.okx_rest import OkxRestCollector
from market.collectors.cex.options_rest import DEFAULT_REST_OPTIONS
from market.config import Settings
from market.ports import OiHistorySource
from netkit import ExchangeApiError, HttpStatusError, ResponseFormatError

FAPI = "https://fapi.binance.com/futures/data/openInterestHist"
DAPI = "https://dapi.binance.com/futures/data/openInterestHist"
BYBIT_OI = "https://api.bybit.com/v5/market/open-interest"
BYBIT_MARK = "https://api.bybit.com/v5/market/mark-price-kline"
OKX = "https://www.okx.com/api/v5/rubik/stat/contracts/open-interest-history"
MIN = 60_000
STEP = 5 * MIN
HOUR = 60 * MIN
DAY = 24 * HOUR
LO = 1_798_092_300_000
HI = LO + 6 * STEP
NOW = HI + 2 * HOUR
GRID = [LO + i * STEP for i in range(6)]


def _binance(settings: Settings, now_ms: int = NOW, page: int = 500) -> BinanceRestCollector:
    options = replace(DEFAULT_REST_OPTIONS, binance_oi_page=page)
    return build_binance_rest(settings, clock=FixedClock(now_ms), options=options)


def _coinm(settings: Settings, now_ms: int = NOW) -> BinanceCoinmRestCollector:
    return build_binance_coinm_rest(settings, clock=FixedClock(now_ms))


def _bybit(settings: Settings, now_ms: int = NOW, page: int = 200) -> BybitRestCollector:
    options = replace(DEFAULT_REST_OPTIONS, bybit_oi_page=page)
    return build_bybit_rest(settings, clock=FixedClock(now_ms), options=options)


def _okx(settings: Settings, now_ms: int = NOW, page: int = 100) -> OkxRestCollector:
    options = replace(DEFAULT_REST_OPTIONS, okx_oi_page=page)
    return build_okx_rest(settings, clock=FixedClock(now_ms), options=options)


def _coinm_info(load: Any) -> respx.Route:
    return respx.get("https://dapi.binance.com/dapi/v1/exchangeInfo").respond(
        json=load("binance", "coinm_exchange_info_trimmed")
    )


def _bybit_routes(load: Any) -> tuple[respx.Route, respx.Route]:
    return (
        respx.get(BYBIT_OI).respond(json=load("bybit", "open_interest_5min")),
        respx.get(BYBIT_MARK).respond(json=load("bybit", "mark_price_kline_5m")),
    )


def test_which_venues_have_history(settings: Settings) -> None:
    for build in (_binance, _coinm, _bybit, _okx):
        assert isinstance(build(settings), OiHistorySource)
    assert not isinstance(build_coinbase_rest(settings), OiHistorySource)


@respx.mock
async def test_binance_linear(settings: Settings, load: Any) -> None:
    route = respx.get(FAPI).respond(json=load("binance", "perp_open_interest_hist_5m"))
    snaps = await _binance(settings).fetch_oi_history("BTC", LO, HI, "5m")
    assert dict(route.calls.last.request.url.params) == {
        "symbol": "BTCUSDT", "period": "5m", "startTime": str(LO), "endTime": str(HI - 1),
        "limit": "500",
    }  # fmt: skip
    assert [snap.ts_ms for snap in snaps] == GRID, "timestamp 就是快照时刻，不平移"
    first = snaps[0]
    assert (first.venue, first.symbol) == ("binance", "BTC")
    assert (first.oi_base, first.oi_usd) == (115751.942, 5519041019.3658)


@respx.mock
async def test_binance_coinm_converts_contracts(settings: Settings, load: Any) -> None:
    """单位是张：美元 = 张数 × 100（与实时同一个面值），币数量取接口折好的那一列。"""
    info = _coinm_info(load)
    route = respx.get(DAPI).respond(json=load("binance", "coinm_open_interest_hist_5m"))
    snaps = await _coinm(settings).fetch_oi_history("BTC", LO, HI, "5m")
    params = route.calls.last.request.url.params
    assert (params["pair"], params["contractType"]) == ("BTCUSD", "PERPETUAL")
    assert [snap.ts_ms for snap in snaps] == GRID
    assert snaps[0].venue == "binance_coinm"
    assert (snaps[0].oi_base, snaps[0].oi_usd) == (15990.33770792, 761_760_500.0)
    assert info.call_count == 1


@respx.mock
async def test_bybit_is_single_sided_and_priced_at_the_same_moment(
    settings: Settings, load: Any
) -> None:
    oi, mark = _bybit_routes(load)
    snaps = await _bybit(settings).fetch_oi_history("BTC", LO, HI, "5m")
    assert dict(oi.calls.last.request.url.params) == {
        "category": "linear", "symbol": "BTCUSDT", "intervalTime": "5min", "startTime": str(LO),
        "endTime": str(HI - 1), "limit": "200",
    }  # fmt: skip
    asked = mark.calls.last.request.url.params
    assert (asked["interval"], asked["start"], asked["end"]) == ("5", str(LO), str(HI - 1))
    assert [snap.ts_ms for snap in snaps] == GRID, "接口按时间降序返回，这里升序"
    assert snaps[0].oi_base == 35508.175, "取单边字段，不是两侧之和 71016.349"
    assert snaps[0].oi_usd == pytest.approx(35508.175 * 47681.98), "该时刻开盘那根标记价的开盘价"


@respx.mock
async def test_bybit_halves_the_two_sided_value_when_single_is_missing(
    settings: Settings, load: Any, caplog: pytest.LogCaptureFixture
) -> None:
    body = load("bybit", "open_interest_5min")
    for row in body["result"]["list"]:
        del row["singleOpenInterest"]
    _, _ = _bybit_routes(load)
    respx.get(BYBIT_OI).respond(json=body)
    snaps = await _bybit(settings).fetch_oi_history("BTC", LO, HI, "5m")
    assert snaps[0].oi_base == pytest.approx(71016.349 / 2)
    records = [r for r in caplog.records if r.getMessage() == "oi_history_single_side_missing"]
    assert len(records) == 1, "几百行只记一条"


@respx.mock
async def test_bybit_drops_points_without_a_price(settings: Settings, load: Any) -> None:
    """标记价缺那一根：该时刻没法折成美元，宁可缺着。"""
    _bybit_routes(load)
    body = load("bybit", "mark_price_kline_5m")
    body["result"]["list"] = [row for row in body["result"]["list"] if row[0] != str(GRID[2])]
    respx.get(BYBIT_MARK).respond(json=body)
    snaps = await _bybit(settings).fetch_oi_history("BTC", LO, HI, "5m")
    assert [snap.ts_ms for snap in snaps] == [ts for ts in GRID if ts != GRID[2]]


@respx.mock
async def test_okx_rows_carry_the_value_at_the_end_of_their_period(
    settings: Settings, load: Any
) -> None:
    """行的 ts 是周期起点、值是周期末：快照时刻要加一个周期。`begin` / `end` 都是开区间。"""
    route = respx.get(OKX).respond(json=load("okx", "open_interest_history_5m"))
    snaps = await _okx(settings).fetch_oi_history("BTC", LO, HI, "5m")
    assert dict(route.calls.last.request.url.params) == {
        "instId": "BTC-USDT-SWAP", "period": "5m", "begin": str(LO - STEP - 1),
        "end": str(HI - STEP), "limit": "100",
    }  # fmt: skip
    assert [snap.ts_ms for snap in snaps] == GRID
    first = snaps[0]
    assert first.venue == "okx"
    assert first.oi_base == pytest.approx(32292.5845)
    assert first.oi_usd == pytest.approx(1539196976.866)


@respx.mock
async def test_okx_skips_periods_that_are_not_final_yet(settings: Settings, load: Any) -> None:
    """进行中的那一行会一直变，刚结束的也要过约两分钟才更新到位（实测）。"""
    respx.get(OKX).respond(json=load("okx", "open_interest_history_5m"))
    last = GRID[-1]
    early = await _okx(settings, now_ms=last + 2 * MIN).fetch_oi_history("BTC", LO, HI, "5m")
    assert [snap.ts_ms for snap in early] == GRID[:-1]
    late = await _okx(settings, now_ms=last + 3 * MIN).fetch_oi_history("BTC", LO, HI, "5m")
    assert [snap.ts_ms for snap in late] == GRID


@respx.mock
@pytest.mark.parametrize(
    ("build", "url", "fixture"),
    [
        (_binance, FAPI, ("binance", "perp_open_interest_hist_5m")),
        (_bybit, BYBIT_OI, ("bybit", "open_interest_5min")),
        (_okx, OKX, ("okx", "open_interest_history_5m")),
    ],
    ids=["binance", "bybit", "okx"],
)
async def test_long_windows_are_paged(
    settings: Settings, load: Any, build: Callable[..., Any], url: str, fixture: tuple[str, str]
) -> None:
    """切成每段恰好一页的小窗口，与返回顺序无关；重复给的点只留一份。"""
    respx.get(BYBIT_MARK).respond(json=load("bybit", "mark_price_kline_5m"))
    route = respx.get(url).respond(json=load(*fixture))
    snaps = await build(settings, page=2).fetch_oi_history("BTC", LO + 1, HI - 1, "5m")
    assert route.call_count == 3
    assert [snap.ts_ms for snap in snaps] == GRID[1:], "窗口左闭右开，只留网格上的点"


@respx.mock
async def test_hourly_period_names(settings: Settings, load: Any) -> None:
    empty_bybit = {"retCode": 0, "result": {"list": []}}
    routes = {
        "binance": respx.get(FAPI).respond(json=[]),
        "coinm": respx.get(DAPI).respond(json=[]),
        "bybit": respx.get(BYBIT_OI).respond(json=empty_bybit),
        "okx": respx.get(OKX).respond(json={"code": "0", "data": []}),
    }
    mark = respx.get(BYBIT_MARK).respond(json=empty_bybit)
    _coinm_info(load)
    for build in (_binance, _coinm, _bybit, _okx):
        assert await build(settings).fetch_oi_history("BTC", LO - DAY, LO, "1h") == []
    asked = {name: route.calls.last.request.url.params for name, route in routes.items()}
    assert (asked["binance"]["period"], asked["coinm"]["period"]) == ("1h", "1h")
    assert (asked["bybit"]["intervalTime"], asked["okx"]["period"]) == ("1h", "1H")
    assert mark.call_count == 0, "没有持仓行就不必查标记价"


@respx.mock
async def test_binance_never_asks_beyond_its_retention(settings: Settings, load: Any) -> None:
    """起点早于 30 天，币安整个请求都会报错（-1130），所以由采集器收紧。"""
    routes = [respx.get(FAPI).respond(json=[]), respx.get(DAPI).respond(json=[])]
    _coinm_info(load)
    await _binance(settings).fetch_oi_history("BTC", NOW - 31 * DAY, NOW, "1h")
    await _coinm(settings).fetch_oi_history("BTC", NOW - 31 * DAY, NOW, "1h")
    for route in routes:
        first = int(route.calls[0].request.url.params["startTime"])
        assert 0 < first - (NOW - 30 * DAY) <= HOUR + 15 * MIN
        assert first % HOUR == 0
    calls = sum(route.call_count for route in routes)
    assert (
        await _binance(settings).fetch_oi_history("BTC", NOW - 60 * DAY, NOW - 50 * DAY, "1h") == []
    )
    assert sum(route.call_count for route in routes) == calls, "整个窗口都在保留期外就不出网"


@respx.mock
async def test_failures_are_raised_not_half_returned(settings: Settings, load: Any) -> None:
    respx.get(FAPI).respond(status_code=400, json={"code": -1130, "msg": "invalid startTime"})
    with pytest.raises(HttpStatusError):
        await _binance(settings).fetch_oi_history("BTC", LO, HI, "5m")
    respx.get(FAPI).respond(json=[{"timestamp": LO, "sumOpenInterest": "0"}])
    with pytest.raises(ResponseFormatError):
        await _binance(settings).fetch_oi_history("BTC", LO, HI, "5m")
    respx.get(BYBIT_OI).respond(json={"retCode": 10001, "retMsg": "params error", "result": {}})
    with pytest.raises(ExchangeApiError):
        await _bybit(settings).fetch_oi_history("BTC", LO, HI, "5m")
    respx.get(OKX).respond(json={"code": "0", "data": [["1", "2"]]})
    with pytest.raises(ResponseFormatError):
        await _okx(settings).fetch_oi_history("BTC", LO, HI, "5m")
