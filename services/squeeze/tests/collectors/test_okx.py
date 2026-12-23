"""OKX 采集器：用录制的真实响应经 respx 回放。"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import respx

from common.clock import FixedClock
from squeeze.collectors import build_okx_collector
from squeeze.collectors.config import CollectorSettings
from squeeze.collectors.errors import ExchangeApiError
from squeeze.collectors.okx_parse import parse_funding
from squeeze.domain import ExchangeCollector

OKX = "https://www.okx.com"
M15 = 900_000
HOUR = 3_600_000
PAGE_END = 1_797_649_200_000  # candles_15m_page1 夹具请求时的 after
BTC = "BTC-USDT-SWAP"
PEPE = "PEPE-USDT-SWAP"

RUBIK = {
    "/api/v5/rubik/stat/contracts/open-interest-history": "oi_history",
    "/api/v5/rubik/stat/contracts/long-short-position-ratio-contract-top-trader": "ls_pos_top",
    "/api/v5/rubik/stat/contracts/long-short-account-ratio-contract": "ls_acct",
    "/api/v5/rubik/stat/taker-volume-contract": "taker_volume",
}


def _mock_universe(load: Any) -> dict[str, respx.Route]:
    def route(path: str, params: dict[str, str], name: str) -> respx.Route:
        return respx.get(f"{OKX}{path}", params=params).respond(json=load("okx", name))

    return {
        "instruments": route(
            "/api/v5/public/instruments", {"instType": "SWAP"}, "instruments_SWAP"
        ),
        "tickers": route("/api/v5/market/tickers", {"instType": "SWAP"}, "tickers_SWAP"),
        "funding": route("/api/v5/public/funding-rate", {"instId": "ANY"}, "funding_rate_ANY"),
        "mark": route("/api/v5/public/mark-price", {"instType": "SWAP"}, "mark_price_SWAP"),
        "index": route("/api/v5/market/index-tickers", {"quoteCcy": "USDT"}, "index_tickers_USDT"),
    }


def _mock_deep_shared(load: Any) -> None:
    respx.get(f"{OKX}/api/v5/public/open-interest", params={"instType": "SWAP"}).respond(
        json=load("okx", "open_interest_SWAP")
    )
    respx.get(f"{OKX}/api/v5/public/funding-rate", params={"instId": "ANY"}).respond(
        json=load("okx", "funding_rate_ANY")
    )


def _mock_deep_inst(load: Any, inst_id: str) -> None:
    for path, name in RUBIK.items():
        respx.get(f"{OKX}{path}", params={"instId": inst_id}).respond(
            json=load("okx", f"{name}_{inst_id}")
        )
    for bar in ("1Dutc", "4H"):
        respx.get(f"{OKX}/api/v5/market/candles", params={"instId": inst_id, "bar": bar}).respond(
            json=load("okx", f"candles_{bar}_{inst_id}")
        )


def _mock_bad_inst(load: Any, inst_id: str) -> None:
    bad = load("okx", "rubik_error")
    for path in (*RUBIK, "/api/v5/market/candles"):
        respx.get(f"{OKX}{path}", params={"instId": inst_id}).respond(json=bad)


def _collector(settings: CollectorSettings, now_ms: int, fake_sleep: Any) -> Any:
    return build_okx_collector(settings, clock=FixedClock(now_ms), sleep=fake_sleep)


def _by_id(load: Any, name: str, inst_id: str) -> dict[str, str]:
    rows: list[dict[str, str]] = load("okx", name)["data"]
    return next(row for row in rows if row["instId"] == inst_id)


@respx.mock
async def test_fetch_universe_keeps_only_live_usdt_linear_crypto_swaps(
    settings: CollectorSettings, now_ms: int, fake_sleep: Any, load_fixture: Any
) -> None:
    _mock_universe(load_fixture)
    collector = _collector(settings, now_ms, fake_sleep)
    try:
        rows = {r.inst_id: r for r in await collector.fetch_universe()}
    finally:
        await collector.aclose()

    # 夹具里还有币本位（BTC-USD-SWAP）、股票（AAPL）、商品（XAU）合约，全部应被过滤。
    assert set(rows) == {BTC, "ETH-USDT-SWAP", PEPE, "O-USDT-SWAP", "AXIS-USDT-SWAP"}
    ticker = _by_id(load_fixture, "tickers_SWAP", BTC)
    last, open24h = float(ticker["last"]), float(ticker["open24h"])
    btc = rows[BTC]
    assert btc.exchange == "okx"
    assert btc.sym == "BTC"
    assert btc.price == last
    assert btc.chg_24h_pct == pytest.approx((last / open24h - 1) * 100)
    # volCcy24h 对合约是 base 币数量，乘最新价换算成美元成交额。
    assert btc.vol_24h_usd == pytest.approx(float(ticker["volCcy24h"]) * last)
    funding = _by_id(load_fixture, "funding_rate_ANY", BTC)
    assert btc.funding_pct == pytest.approx(float(funding["fundingRate"]) * 100)
    assert btc.mark_price == float(_by_id(load_fixture, "mark_price_SWAP", BTC)["markPx"])
    assert btc.index_price == float(_by_id(load_fixture, "index_tickers_USDT", "BTC-USDT")["idxPx"])
    assert rows[PEPE].sym == "PEPE"
    assert isinstance(collector, ExchangeCollector)
    assert collector.name == "okx"
    assert collector.health().source == "okx.rest"
    assert collector.health().ok is True


@respx.mock
async def test_fetch_universe_tolerates_optional_endpoint_failures(
    settings: CollectorSettings, now_ms: int, fake_sleep: Any, load_fixture: Any
) -> None:
    routes = _mock_universe(load_fixture)
    routes["funding"].respond(503)
    routes["mark"].respond(
        json={"code": "50001", "msg": "Service temporarily unavailable", "data": []}
    )
    routes["index"].respond(json={"code": "0", "msg": "", "data": []})
    collector = _collector(settings, now_ms, fake_sleep)
    try:
        rows = {r.inst_id: r for r in await collector.fetch_universe()}
        errors = collector.pop_errors()
    finally:
        await collector.aclose()

    assert len(rows) == 5
    assert rows[BTC].funding_pct is None
    assert rows[BTC].mark_price is None
    assert rows[BTC].index_price is None
    assert any("funding-rate" in e for e in errors)
    assert any("mark-price" in e and "50001" in e for e in errors)


@respx.mock
async def test_fetch_universe_raises_on_business_error(
    settings: CollectorSettings, now_ms: int, fake_sleep: Any, load_fixture: Any
) -> None:
    routes = _mock_universe(load_fixture)
    routes["instruments"].respond(json=load_fixture("okx", "error_bad_inst"))
    collector = _collector(settings, now_ms, fake_sleep)
    try:
        with pytest.raises(ExchangeApiError) as exc:
            await collector.fetch_universe()
    finally:
        await collector.aclose()
    assert exc.value.code == "51001"


@respx.mock
async def test_business_rate_limit_code_is_retried(
    settings: CollectorSettings, now_ms: int, fake_sleep: Any, load_fixture: Any
) -> None:
    route = respx.get(f"{OKX}/api/v5/public/instruments", params={"instType": "SPOT"})
    route.side_effect = [
        httpx.Response(200, json={"code": "50011", "msg": "Too Many Requests", "data": []}),
        httpx.Response(200, json=load_fixture("okx", "instruments_SPOT")),
    ]
    collector = _collector(settings, now_ms, fake_sleep)
    try:
        bases = await collector.fetch_spot_bases()
    finally:
        await collector.aclose()
    assert route.call_count == 2
    # BTC-USDC、ETH-EUR 不是 USDT 报价。
    assert bases == frozenset({"BTC", "ETH", "PEPE", "SATS"})


@respx.mock
async def test_fetch_deep_builds_rows_and_isolates_bad_instrument(
    settings: CollectorSettings, now_ms: int, fake_sleep: Any, load_fixture: Any
) -> None:
    _mock_deep_shared(load_fixture)
    _mock_deep_inst(load_fixture, BTC)
    _mock_deep_inst(load_fixture, PEPE)
    _mock_bad_inst(load_fixture, "NOPE-USDT-SWAP")
    collector = _collector(settings, now_ms, fake_sleep)
    try:
        rows = {r.inst_id: r for r in await collector.fetch_deep([BTC, "NOPE-USDT-SWAP", PEPE])}
        errors = collector.pop_errors()
    finally:
        await collector.aclose()

    assert set(rows) == {BTC, PEPE}
    btc = rows[BTC]
    assert btc.exchange == "okx"
    assert btc.oi_usd == float(_by_id(load_fixture, "open_interest_SWAP", BTC)["oiUsd"])
    assert len(btc.oi_hist) == 60
    assert [p.ts_ms for p in btc.oi_hist] == sorted(p.ts_ms for p in btc.oi_hist)
    assert btc.oi_hist[-1].ts_ms - btc.oi_hist[0].ts_ms >= 48 * HOUR
    assert btc.oi_hist[-1].oi_usd == pytest.approx(1458428831.9700057)
    assert btc.fr_int_h == 8
    assert btc.top_ls == pytest.approx(0.9163151940824426)
    assert btc.glb_ls == pytest.approx(2.1108761542256996)
    # 主动买卖比取最近一个「已走完」的 1 小时桶：[ts, sellVol, buyVol]。
    assert btc.taker_bs == pytest.approx(104330152.93231 / 129245130.16515)
    assert len(btc.klines_1d) == 39
    assert len(btc.klines_4h) == 3
    assert [k.open_ms for k in btc.klines_4h] == sorted(k.open_ms for k in btc.klines_4h)
    raw_4h = load_fixture("okx", f"candles_4H_{BTC}")["data"]
    confirmed = [row for row in raw_4h if row[8] == "1"]
    assert btc.klines_4h[-1].open_ms == int(confirmed[0][0])
    assert btc.klines_4h[-1].close == float(confirmed[0][4])
    assert btc.klines_4h[-1].vol_usd == float(confirmed[0][7])
    assert len(rows[PEPE].klines_1d) == 40
    assert rows[PEPE].oi_usd is not None

    assert any(e.startswith("okx:NOPE-USDT-SWAP") for e in errors)
    assert not any(BTC in e for e in errors)


@respx.mock
async def test_fetch_deep_partial_failure_keeps_other_fields(
    settings: CollectorSettings, now_ms: int, fake_sleep: Any, load_fixture: Any
) -> None:
    respx.get(f"{OKX}/api/v5/public/open-interest").respond(503)
    respx.get(f"{OKX}/api/v5/public/funding-rate").respond(503)
    _mock_deep_inst(load_fixture, BTC)
    respx.get(f"{OKX}/api/v5/rubik/stat/taker-volume-contract", params={"instId": BTC}).respond(
        json={"code": "0", "msg": "", "data": []}
    )
    collector = _collector(settings, now_ms, fake_sleep)
    try:
        rows = await collector.fetch_deep([BTC])
        errors = collector.pop_errors()
    finally:
        await collector.aclose()

    assert len(rows) == 1
    assert rows[0].oi_usd is None
    assert rows[0].fr_int_h is None
    assert rows[0].taker_bs is None
    assert rows[0].top_ls is not None
    assert len(rows[0].oi_hist) == 60
    assert any("open-interest" in e for e in errors)


def test_funding_interval_comes_from_settlement_time_gap(load_fixture: Any) -> None:
    funding = parse_funding(load_fixture("okx", "funding_rate_ANY")["data"])
    assert funding["O-USDT-SWAP"].interval_h == 1
    assert funding["AXIS-USDT-SWAP"].interval_h == 2
    assert funding[BTC].interval_h == 8
    assert funding[BTC].rate_pct == pytest.approx(
        float(_by_id(load_fixture, "funding_rate_ANY", BTC)["fundingRate"]) * 100
    )


def test_funding_interval_unknown_when_times_missing() -> None:
    rows = [
        {"instId": "A-USDT-SWAP", "fundingRate": "", "fundingTime": "1000", "nextFundingTime": ""},
        {
            "instId": "B-USDT-SWAP",
            "fundingRate": "0.0001",
            "fundingTime": "0",
            "nextFundingTime": "5400000",
        },
        {"fundingRate": "0.0001"},
    ]
    funding = parse_funding(rows)
    assert funding["A-USDT-SWAP"].interval_h is None
    assert funding["A-USDT-SWAP"].rate_pct is None
    # 1.5 小时不是整数小时，宁可报未知。
    assert funding["B-USDT-SWAP"].interval_h is None
    assert set(funding) == {"A-USDT-SWAP", "B-USDT-SWAP"}


@respx.mock
async def test_fetch_klines_15m_paginates_backwards(
    settings: CollectorSettings, now_ms: int, fake_sleep: Any, load_fixture: Any
) -> None:
    start = PAGE_END - 10 * M15
    page1 = respx.get(
        f"{OKX}/api/v5/market/history-candles",
        params={"instId": BTC, "bar": "15m", "after": str(PAGE_END)},
    ).respond(json=load_fixture("okx", f"candles_15m_page1_{BTC}"))
    page2 = respx.get(
        f"{OKX}/api/v5/market/history-candles",
        params={"instId": BTC, "bar": "15m", "after": str(PAGE_END - 5 * M15)},
    ).respond(json=load_fixture("okx", f"candles_15m_page2_{BTC}"))
    paged = settings.model_copy(update={"okx_candles_page": 5})
    collector = _collector(paged, now_ms, fake_sleep)
    try:
        klines = await collector.fetch_klines_15m(BTC, start, PAGE_END)
    finally:
        await collector.aclose()

    assert (page1.call_count, page2.call_count) == (1, 1)
    assert [k.open_ms for k in klines] == [start + i * M15 for i in range(10)]
    newest = load_fixture("okx", f"candles_15m_page1_{BTC}")["data"][0]
    assert klines[-1].close == float(newest[4])
    assert klines[-1].vol_usd == float(newest[7])


@respx.mock
async def test_fetch_klines_15m_drops_unconfirmed_and_out_of_range(
    settings: CollectorSettings, now_ms: int, fake_sleep: Any, load_fixture: Any
) -> None:
    raw = load_fixture("okx", f"candles_15m_{BTC}")["data"]
    assert raw[0][8] == "0"  # 录制时最新一根尚未收盘
    respx.get(f"{OKX}/api/v5/market/history-candles").respond(
        json={"code": "0", "msg": "", "data": raw}
    )
    newest, oldest = int(raw[0][0]), int(raw[-1][0])
    collector = _collector(settings, now_ms, fake_sleep)
    try:
        klines = await collector.fetch_klines_15m(BTC, oldest + M15, newest + M15)
    finally:
        await collector.aclose()
    assert [k.open_ms for k in klines] == sorted(int(row[0]) for row in raw[1:-1])


async def test_fetch_klines_15m_empty_range(
    settings: CollectorSettings, now_ms: int, fake_sleep: Any
) -> None:
    collector = _collector(settings, now_ms, fake_sleep)
    try:
        assert await collector.fetch_klines_15m(BTC, 20, 10) == []
    finally:
        await collector.aclose()
