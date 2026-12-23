"""币安采集器：用录制的真实响应经 respx 回放。"""

from __future__ import annotations

import logging
from typing import Any

import httpx
import pytest
import respx

from common.clock import FixedClock
from squeeze.collectors import build_binance_collector
from squeeze.collectors.binance_parse import kline_weight, parse_funding_intervals
from squeeze.collectors.config import CollectorSettings
from squeeze.collectors.errors import HttpRequestError
from squeeze.domain import ExchangeCollector

FAPI = "https://fapi.binance.com"
SPOT = "https://api.binance.com"
M15 = 900_000
HOUR = 3_600_000
RANGE_END = 1_797_649_200_000  # klines_15m_range 夹具的右边界（不含）

DEEP_PARTS = {
    "/fapi/v1/openInterest": "openInterest",
    "/futures/data/openInterestHist": "openInterestHist",
    "/futures/data/topLongShortPositionRatio": "topLongShortPositionRatio",
    "/futures/data/globalLongShortAccountRatio": "globalLongShortAccountRatio",
    "/futures/data/takerlongshortRatio": "takerlongshortRatio",
}


def _mock_universe(load: Any) -> dict[str, respx.Route]:
    return {
        "exchangeInfo": respx.get(f"{FAPI}/fapi/v1/exchangeInfo").respond(
            json=load("binance", "exchangeInfo")
        ),
        "ticker": respx.get(f"{FAPI}/fapi/v1/ticker/24hr").respond(
            json=load("binance", "ticker_24hr")
        ),
        "premium": respx.get(f"{FAPI}/fapi/v1/premiumIndex").respond(
            json=load("binance", "premiumIndex")
        ),
    }


def _mock_deep_symbol(load: Any, symbol: str) -> None:
    for path, name in DEEP_PARTS.items():
        respx.get(f"{FAPI}{path}", params={"symbol": symbol}).respond(
            json=load("binance", f"{name}_{symbol}")
        )
    for interval in ("1d", "4h"):
        respx.get(
            f"{FAPI}/fapi/v1/klines", params={"symbol": symbol, "interval": interval}
        ).respond(json=load("binance", f"klines_{interval}_{symbol}"))


def _mock_bad_symbol(load: Any, symbol: str) -> None:
    bad = load("binance", "error_bad_symbol")
    for path in (*DEEP_PARTS, "/fapi/v1/klines"):
        respx.get(f"{FAPI}{path}", params={"symbol": symbol}).respond(400, json=bad)


def _mock_deep_shared(load: Any) -> None:
    respx.get(f"{FAPI}/fapi/v1/premiumIndex").respond(json=load("binance", "premiumIndex"))
    respx.get(f"{FAPI}/fapi/v1/fundingInfo").respond(json=load("binance", "fundingInfo"))


def _collector(settings: CollectorSettings, now_ms: int, fake_sleep: Any) -> Any:
    return build_binance_collector(settings, clock=FixedClock(now_ms), sleep=fake_sleep)


@respx.mock
async def test_fetch_universe_keeps_only_trading_usdt_crypto_perps(
    settings: CollectorSettings, now_ms: int, fake_sleep: Any, load_fixture: Any
) -> None:
    _mock_universe(load_fixture)
    collector = _collector(settings, now_ms, fake_sleep)
    try:
        rows = {r.inst_id: r for r in await collector.fetch_universe()}
    finally:
        await collector.aclose()

    # 夹具里还有 SETTLING、TRADIFI_PERPETUAL、INDEX、季度交割、USDC 本位，全部应被过滤。
    assert set(rows) == {"BTCUSDT", "ETHUSDT", "1000PEPEUSDT", "OUSDT"}
    ticker = next(t for t in load_fixture("binance", "ticker_24hr") if t["symbol"] == "BTCUSDT")
    premium = next(p for p in load_fixture("binance", "premiumIndex") if p["symbol"] == "BTCUSDT")
    btc = rows["BTCUSDT"]
    assert btc.exchange == "binance"
    assert btc.sym == "BTC"
    assert btc.price == float(ticker["lastPrice"])
    assert btc.chg_24h_pct == float(ticker["priceChangePercent"])
    assert btc.vol_24h_usd == float(ticker["quoteVolume"])
    assert btc.funding_pct == pytest.approx(float(premium["lastFundingRate"]) * 100)
    assert btc.mark_price == float(premium["markPrice"])
    assert btc.index_price == float(premium["indexPrice"])
    # 1000 倍合约的 sym 归一成与 OKX、现货一致的 base。
    assert rows["1000PEPEUSDT"].sym == "PEPE"
    assert collector.health().ok is True
    assert collector.health().source == "binance.rest"
    assert isinstance(collector, ExchangeCollector)
    assert collector.name == "binance"


@respx.mock
async def test_fetch_universe_skips_symbols_without_ticker_and_tolerates_missing_premium(
    settings: CollectorSettings, now_ms: int, fake_sleep: Any, load_fixture: Any
) -> None:
    tickers = [t for t in load_fixture("binance", "ticker_24hr") if t["symbol"] != "OUSDT"]
    respx.get(f"{FAPI}/fapi/v1/exchangeInfo").respond(json=load_fixture("binance", "exchangeInfo"))
    respx.get(f"{FAPI}/fapi/v1/ticker/24hr").respond(json=tickers)
    respx.get(f"{FAPI}/fapi/v1/premiumIndex").respond(503)
    collector = _collector(settings, now_ms, fake_sleep)
    try:
        rows = {r.inst_id: r for r in await collector.fetch_universe()}
        errors = collector.pop_errors()
    finally:
        await collector.aclose()

    assert set(rows) == {"BTCUSDT", "ETHUSDT", "1000PEPEUSDT"}
    assert rows["BTCUSDT"].funding_pct is None
    assert rows["BTCUSDT"].mark_price is None
    assert any("premiumIndex" in e for e in errors)
    assert collector.pop_errors() == ()


@respx.mock
async def test_fetch_universe_raises_when_core_endpoint_fails(
    settings: CollectorSettings, now_ms: int, fake_sleep: Any, load_fixture: Any
) -> None:
    routes = _mock_universe(load_fixture)
    routes["exchangeInfo"].respond(503)
    # 健康判定按「连续失败次数」计；这里把阈值调到 1，方便断言一次彻底失败就降级。
    strict = settings.model_copy(update={"http_health_fail_threshold": 1})
    collector = _collector(strict, now_ms, fake_sleep)
    try:
        with pytest.raises(HttpRequestError):
            await collector.fetch_universe()
    finally:
        await collector.aclose()
    health = collector.health()
    # 两个核心端点并发请求，谁最后完成不确定：只要最后一次是失败就应降级。
    assert health.ok is False or health.last_ok_ms == now_ms
    assert routes["exchangeInfo"].call_count == 3


@respx.mock
async def test_fetch_spot_bases(
    settings: CollectorSettings, now_ms: int, fake_sleep: Any, load_fixture: Any
) -> None:
    route = respx.get(
        f"{SPOT}/api/v3/exchangeInfo",
        params={"permissions": "SPOT", "symbolStatus": "TRADING", "showPermissionSets": "false"},
    ).respond(json=load_fixture("binance", "spot_exchangeInfo"))
    collector = _collector(settings, now_ms, fake_sleep)
    try:
        bases = await collector.fetch_spot_bases()
    finally:
        await collector.aclose()
    assert route.call_count == 1
    # ETHBTC、BTCUSDC 不是 USDT 报价；1000SATS 归一为 SATS；1INCH 不能被误剥前缀。
    assert bases == frozenset({"BTC", "ETH", "PEPE", "SATS", "1INCH"})


@respx.mock
async def test_fetch_deep_builds_rows_and_isolates_bad_symbol(
    settings: CollectorSettings,
    now_ms: int,
    fake_sleep: Any,
    load_fixture: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _mock_deep_shared(load_fixture)
    _mock_deep_symbol(load_fixture, "BTCUSDT")
    _mock_deep_symbol(load_fixture, "1000PEPEUSDT")
    _mock_bad_symbol(load_fixture, "NOPEUSDT")
    caplog.set_level(logging.WARNING)
    collector = _collector(settings, now_ms, fake_sleep)
    try:
        rows = {
            r.inst_id: r
            for r in await collector.fetch_deep(["BTCUSDT", "NOPEUSDT", "1000PEPEUSDT"])
        }
        errors = collector.pop_errors()
    finally:
        await collector.aclose()

    assert set(rows) == {"BTCUSDT", "1000PEPEUSDT"}
    btc = rows["BTCUSDT"]
    mark = next(
        float(p["markPrice"])
        for p in load_fixture("binance", "premiumIndex")
        if p["symbol"] == "BTCUSDT"
    )
    assert btc.exchange == "binance"
    assert btc.oi_usd == pytest.approx(114046.932 * mark)
    assert len(btc.oi_hist) == 60
    assert [p.ts_ms for p in btc.oi_hist] == sorted(p.ts_ms for p in btc.oi_hist)
    assert btc.oi_hist[-1].ts_ms - btc.oi_hist[0].ts_ms >= 48 * HOUR
    assert btc.oi_hist[-1].oi_usd == pytest.approx(5325919550.9377)
    assert btc.fr_int_h == 8
    assert btc.top_ls == 2.0044
    assert btc.glb_ls == 2.2279
    assert btc.taker_bs == 0.7328
    # 录制时各带一根未收盘 K 线，必须被剔除。
    assert len(btc.klines_1d) == 39
    assert len(btc.klines_4h) == 3
    assert all(k.open_ms + 4 * HOUR <= now_ms for k in btc.klines_4h)
    assert [k.open_ms for k in btc.klines_1d] == sorted(k.open_ms for k in btc.klines_1d)
    raw_4h = load_fixture("binance", "klines_4h_BTCUSDT")
    assert btc.klines_4h[0].vol_usd == float(raw_4h[0][7])
    assert btc.klines_4h[0].close == float(raw_4h[0][4])
    assert len(rows["1000PEPEUSDT"].klines_1d) == 40

    assert any(e.startswith("binance:NOPEUSDT") for e in errors)
    assert not any("BTCUSDT" in e for e in errors)
    assert any(r.getMessage() == "deep_symbol_failed" for r in caplog.records)
    assert collector.health().ok is True


@respx.mock
async def test_fetch_deep_partial_failure_keeps_other_fields(
    settings: CollectorSettings, now_ms: int, fake_sleep: Any, load_fixture: Any
) -> None:
    respx.get(f"{FAPI}/fapi/v1/premiumIndex").respond(json=load_fixture("binance", "premiumIndex"))
    respx.get(f"{FAPI}/fapi/v1/fundingInfo").respond(500)
    _mock_deep_symbol(load_fixture, "BTCUSDT")
    # 同一匹配条件再次注册会覆盖上面的回放：大户多空比持续 500，主动买卖比返回空数组。
    respx.get(
        f"{FAPI}/futures/data/topLongShortPositionRatio", params={"symbol": "BTCUSDT"}
    ).respond(500)
    respx.get(f"{FAPI}/futures/data/takerlongshortRatio", params={"symbol": "BTCUSDT"}).respond(
        json=[]
    )
    collector = _collector(settings, now_ms, fake_sleep)
    try:
        rows = await collector.fetch_deep(["BTCUSDT"])
        errors = collector.pop_errors()
    finally:
        await collector.aclose()

    assert len(rows) == 1
    row = rows[0]
    assert row.top_ls is None
    assert row.taker_bs is None
    assert row.fr_int_h is None
    assert row.glb_ls == 2.2279
    assert row.oi_usd is not None
    assert any("top_ls" in e for e in errors)
    assert any("fundingInfo" in e for e in errors)


async def test_fetch_deep_with_no_symbols_makes_no_requests(
    settings: CollectorSettings, now_ms: int, fake_sleep: Any
) -> None:
    with respx.mock(assert_all_called=False) as router:
        collector = _collector(settings, now_ms, fake_sleep)
        try:
            assert await collector.fetch_deep([]) == []
        finally:
            await collector.aclose()
        assert router.calls.call_count == 0


def test_funding_intervals_from_recorded_info(load_fixture: Any) -> None:
    intervals = parse_funding_intervals(load_fixture("binance", "fundingInfo"))
    assert intervals["OUSDT"] == 1
    assert intervals["BTCUSDT"] == 8
    # 夹具里特意剔除了 ETHUSDT：未列出的合约由采集器按配置的默认间隔处理。
    assert "ETHUSDT" not in intervals


@pytest.mark.parametrize(
    ("limit", "weight"), [(1, 1), (99, 1), (100, 2), (499, 2), (500, 5), (1000, 5), (1500, 10)]
)
def test_kline_weight_matches_documented_table(limit: int, weight: int) -> None:
    assert kline_weight(limit) == weight


@respx.mock
async def test_fetch_klines_15m_single_page(
    settings: CollectorSettings, now_ms: int, fake_sleep: Any, load_fixture: Any
) -> None:
    start = RANGE_END - 10 * M15
    route = respx.get(
        f"{FAPI}/fapi/v1/klines",
        params={
            "symbol": "BTCUSDT",
            "interval": "15m",
            "startTime": start,
            "endTime": RANGE_END - 1,
        },
    ).respond(json=load_fixture("binance", "klines_15m_range_BTCUSDT"))
    collector = _collector(settings, now_ms, fake_sleep)
    try:
        klines = await collector.fetch_klines_15m("BTCUSDT", start, RANGE_END)
    finally:
        await collector.aclose()

    assert route.call_count == 1
    assert [k.open_ms for k in klines] == [start + i * M15 for i in range(10)]
    assert klines[0].open == 45769.80
    assert klines[0].vol_usd == pytest.approx(300150786.3947)


@respx.mock
async def test_fetch_klines_15m_paginates(
    settings: CollectorSettings, now_ms: int, fake_sleep: Any, load_fixture: Any
) -> None:
    raw = load_fixture("binance", "klines_15m_range_BTCUSDT")
    start = RANGE_END - 10 * M15

    def handler(request: httpx.Request) -> httpx.Response:
        begin = int(request.url.params["startTime"])
        limit = int(request.url.params["limit"])
        return httpx.Response(200, json=[row for row in raw if row[0] >= begin][:limit])

    route = respx.get(f"{FAPI}/fapi/v1/klines").mock(side_effect=handler)
    paged = settings.model_copy(update={"klines_15m_page": 4})
    collector = _collector(paged, now_ms, fake_sleep)
    try:
        klines = await collector.fetch_klines_15m("BTCUSDT", start, RANGE_END)
    finally:
        await collector.aclose()

    assert route.call_count == 3
    assert [k.open_ms for k in klines] == [start + i * M15 for i in range(10)]


@respx.mock
async def test_fetch_klines_15m_drops_unclosed_and_out_of_range(
    settings: CollectorSettings, fake_sleep: Any, load_fixture: Any
) -> None:
    raw = load_fixture("binance", "klines_15m_BTCUSDT")
    respx.get(f"{FAPI}/fapi/v1/klines").respond(json=raw)
    last_open = raw[-1][0]
    # 时钟拨到最后一根 K 线的周期中间：它还没收盘。
    collector = _collector(settings, last_open + M15 // 2, fake_sleep)
    try:
        klines = await collector.fetch_klines_15m("BTCUSDT", raw[1][0], last_open + M15)
    finally:
        await collector.aclose()
    assert [k.open_ms for k in klines] == [row[0] for row in raw[1:-1]]


async def test_fetch_klines_15m_empty_range(
    settings: CollectorSettings, now_ms: int, fake_sleep: Any
) -> None:
    collector = _collector(settings, now_ms, fake_sleep)
    try:
        assert await collector.fetch_klines_15m("BTCUSDT", 10, 10) == []
    finally:
        await collector.aclose()
