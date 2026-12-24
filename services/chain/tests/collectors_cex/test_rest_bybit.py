"""Bybit：单边字段、标记价折算、403 冷却、业务码、档位。"""

from __future__ import annotations

import httpx
import pytest

from chain.collectors.cex.bybit import BybitRest
from chain.ports import (
    LiqOrderSource,
    MmrTierSource,
    OiHistorySource,
    RatioSource,
    TakerVolumeSource,
)
from chain.runtime.cex_feed import CexFeed
from chain.testing import ManualClock, MemoryChainStore, default_rules
from netkit import (
    ExchangeApiError,
    HttpRequestError,
    HttpStatusError,
    RateLimitedError,
    ResponseFormatError,
)

from .rest_support import (
    DAY_MS,
    MINUTE_MS,
    NOW_MS,
    STEP_5M,
    FakeServer,
    Handler,
    Query,
    Reply,
    collector,
    newest,
    no_sleep,
    ticks,
)

P_OI = "/v5/market/open-interest"
P_KLINE = "/v5/market/mark-price-kline"
P_RATIO = "/v5/market/account-ratio"
P_RISK = "/v5/market/risk-limit"
LAST = NOW_MS // STEP_5M * STEP_5M


def _ok(rows: list[object]) -> Reply:
    return 200, {"retCode": 0, "retMsg": "OK", "result": {"list": rows, "nextPageCursor": ""}}


def _times(q: Query, start: str, end: str) -> list[int]:
    """两端都含、降序、超过 limit 只留较新一端。"""
    grid = ticks(int(q[start]), min(int(q[end]), NOW_MS), STEP_5M)
    return newest(grid, int(q["limit"]))[::-1]


def _oi(q: Query) -> Reply:
    return _ok(
        [
            {"openInterest": "66000", "singleOpenInterest": "33000", "timestamp": str(ts)}
            for ts in _times(q, "startTime", "endTime")
        ]
    )


def _open_price(ts: int) -> float:
    return 47_000 + ts // STEP_5M % 100


def _kline(q: Query) -> Reply:
    return _ok(
        [
            [str(ts), str(_open_price(ts)), "0", "0", str(_open_price(ts + STEP_5M))]
            for ts in _times(q, "start", "end")
        ]
    )


def _ratio(q: Query) -> Reply:
    times = _times(q, "startTime", "endTime")
    return _ok([{"buyRatio": "0.7", "sellRatio": "0.3", "timestamp": str(t)} for t in times])


def _tier(symbol: str, number: int) -> dict[str, object]:
    return {
        "id": number,
        "symbol": symbol,
        "riskLimitValue": str(300_000 * number),
        "maintenanceMargin": "0.0033",
        "maxLeverage": "150.00",
    }


def _always(code: int) -> Handler:
    return lambda _q: (200, {"retCode": code, "retMsg": "Internal System Error."})


def _source(server: FakeServer, clock: ManualClock | None = None) -> BybitRest:
    source = collector("bybit", server, clock or ManualClock(NOW_MS))
    assert isinstance(source, BybitRest)
    return source


def test_capabilities() -> None:
    source = _source(FakeServer({}))
    for capability in (OiHistorySource, RatioSource, MmrTierSource):
        assert isinstance(source, capability)
    assert not isinstance(source, (TakerVolumeSource, LiqOrderSource))
    assert source.ratio_kinds == {"all_account"}


async def test_oi_pages_and_prices() -> None:
    server = FakeServer({P_OI: _oi, P_KLINE: _kline})
    points = await _source(server).fetch_oi_history("BTC", LAST - 2 * DAY_MS, NOW_MS, "5m")
    assert [p.ts_ms for p in points] == ticks(LAST - 2 * DAY_MS, LAST, STEP_5M)
    assert len(server.queries(P_OI)) == len(server.queries(P_KLINE)) == 3
    assert {q["intervalTime"] for q in server.queries(P_OI)} == {"5min"}
    assert all(p.oi_base == 33_000 for p in points)
    assert all(p.oi_usd == 33_000 * _open_price(p.ts_ms) for p in points)


async def test_missing_single_field_falls_back_to_half() -> None:
    row = {"openInterest": "66000", "singleOpenInterest": "", "timestamp": str(LAST)}
    server = FakeServer({P_OI: lambda _q: _ok([row]), P_KLINE: _kline})
    (point,) = await _source(server).fetch_oi_history("BTC", LAST, NOW_MS, "5m")
    assert point.oi_base == 33_000


async def test_price_falls_back_to_previous_close_then_nearest() -> None:
    def lagging(q: Query) -> Reply:  # 最新两根还没出来
        _status, body = _kline(q)
        return _ok(body["result"]["list"][2:])

    server = FakeServer({P_OI: _oi, P_KLINE: lagging})
    window = (LAST - 3 * STEP_5M, NOW_MS)
    points = await _source(server).fetch_oi_history("BTC", *window, "5m")
    prices = [p.oi_usd / p.oi_base for p in points]
    assert prices[2] == pytest.approx(_open_price(LAST - STEP_5M))  # 上一根的收盘价
    assert prices[3] == prices[2]  # 再往后只能用最近的一根


async def test_no_price_at_all_is_an_error() -> None:
    server = FakeServer({P_OI: _oi, P_KLINE: lambda _q: _ok([])})
    with pytest.raises(ResponseFormatError, match="标记价"):
        await _source(server).fetch_oi_history("BTC", LAST, NOW_MS, "5m")


async def test_empty_oi_page_skips_price_request() -> None:
    server = FakeServer({P_OI: lambda _q: _ok([]), P_KLINE: _kline})
    assert await _source(server).fetch_oi_history("BTC", LAST, NOW_MS, "5m") == []
    assert server.queries(P_KLINE) == []


async def test_ratio() -> None:
    server = FakeServer({P_RATIO: _ratio})
    source = _source(server)
    points = await source.fetch_ratios("BTC", "all_account", LAST - 2 * DAY_MS, NOW_MS, "5m")
    assert (len(points), len(server.calls)) == (577, 2)
    assert {p.long_share for p in points} == {0.7}
    with pytest.raises(ValueError, match="不支持口径"):
        await source.fetch_ratios("BTC", "top_account", LAST, NOW_MS, "5m")


async def test_forbidden_starts_cooldown() -> None:
    clock = ManualClock(NOW_MS)
    server = FakeServer({P_OI: lambda _q: (403, {}), P_KLINE: _kline})
    source = _source(server, clock)
    with pytest.raises(HttpStatusError):
        await source.fetch_oi_history("BTC", LAST, NOW_MS, "5m")
    assert not source.health().ok
    with pytest.raises(RateLimitedError, match="冷却期"):
        await source.fetch_mmr_tiers("BTC")
    assert len(server.calls) == 1  # 冷却期内不出网

    clock.advance(10 * MINUTE_MS)
    server.routes[P_OI] = _oi
    assert await source.fetch_oi_history("BTC", LAST, NOW_MS, "5m")
    assert source.health().ok


@pytest.mark.parametrize("code", [10000, 10006, 10016])  # 服务端超时、限流、服务内部错误
async def test_business_errors(code: int) -> None:
    limited = [True, True]

    def flaky(q: Query) -> Reply:
        if limited:
            limited.pop()
            return 200, {"retCode": code, "retMsg": "try again"}
        return _oi(q)

    server = FakeServer({P_OI: flaky, P_KLINE: _kline})
    assert await _source(server).fetch_oi_history("BTC", LAST, NOW_MS, "5m")
    assert len(server.queries(P_OI)) == 3

    bad = FakeServer({P_OI: lambda _q: (200, {"retCode": 10001, "retMsg": "params error"})})
    with pytest.raises(ExchangeApiError, match="10001"):
        await _source(bad).fetch_oi_history("BTC", LAST, NOW_MS, "5m")


@pytest.mark.parametrize("code", [10000, 10016])
async def test_a_broken_endpoint_is_a_business_error_once_retries_run_out(code: int) -> None:
    """交易所有应答，只是这一个接口此刻坏了：不能报成连不上，否则取数循环会放下整所。"""
    server = FakeServer({P_OI: _always(code), P_KLINE: _kline})
    with pytest.raises(ExchangeApiError, match=str(code)) as info:
        await _source(server).fetch_oi_history("BTC", LAST, NOW_MS, "5m")
    assert info.value.code == str(code)
    assert isinstance(info.value.__cause__, HttpRequestError)
    assert len(server.queries(P_OI)) == 3


async def test_a_persistent_rate_limit_stays_a_request_error() -> None:
    """被限流时继续问别的接口只会更糟：保持请求错误，让取数循环放下整所。"""
    server = FakeServer({P_OI: _always(10006), P_KLINE: _kline})
    with pytest.raises(HttpRequestError, match="10006"):
        await _source(server).fetch_oi_history("BTC", LAST, NOW_MS, "5m")


def _in_turn(*steps: int | None) -> Handler:
    """逐次应答给定的业务码；None = 这一次连接超时。"""
    left = list(steps)

    def handler(_q: Query) -> Reply:
        code = left.pop(0)
        if code is None:
            raise httpx.ConnectTimeout("连不上")
        return 200, {"retCode": code, "retMsg": "Internal System Error."}

    return handler


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        ((10016, None, None), HttpRequestError),  # 先坏后断：这时已经连不上了
        ((None, 10016, 10016), HttpRequestError),  # 网络时断时续，同样别再一条条试
        ((10016, 10016, 10006), HttpRequestError),
        ((10006, 10016, 10016), ExchangeApiError),
    ],
)
async def test_mixed_failures_only_blame_the_endpoint_when_every_attempt_was_answered(
    steps: tuple[int | None, ...], expected: type[Exception]
) -> None:
    server = FakeServer({P_OI: _in_turn(*steps), P_KLINE: _kline})
    with pytest.raises(expected):
        await _source(server).fetch_oi_history("BTC", LAST, NOW_MS, "5m")


@pytest.mark.parametrize(("code", "goes_on"), [(10016, True), (10006, False)])
async def test_one_broken_endpoint_does_not_stop_the_rest_of_the_venue(
    code: int, goes_on: bool
) -> None:
    clock, store = ManualClock(NOW_MS), MemoryChainStore()
    routes = {
        P_OI: _always(code),
        P_KLINE: _kline,
        P_RATIO: _ratio,
        P_RISK: lambda _q: _ok([_tier("BTCUSDT", 1)]),
    }
    server, rules = FakeServer(routes), default_rules().cex
    feed = CexFeed(
        [_source(server, clock)], store, symbol="BTC", rules=rules, mmr_refresh_h=24,
        interval_s=300, repair_interval_s=21_600, clock=clock, sleep=no_sleep,
    )  # fmt: skip
    await feed.poll()
    assert bool(store.ratio_points("bybit", "BTC", "all_account", "5m", 0, 2**60)) is goes_on
    assert bool(store.mmr_tiers("BTC")) is goes_on
    assert str(code) in feed.errors["bybit"]


async def test_tiers_filter_symbol_and_sort() -> None:
    rows: list[object] = [_tier("BTCUSDT", 2), _tier("ETHUSDT", 1), _tier("BTCUSDT", 1)]
    tiers = await _source(FakeServer({P_RISK: lambda _q: _ok(rows)})).fetch_mmr_tiers("BTC")
    assert [(t.tier, t.notional_cap_usd) for t in tiers] == [(1, 300_000), (2, 600_000)]
    with pytest.raises(ResponseFormatError, match="没有 BTCUSDT"):
        await _source(FakeServer({P_RISK: lambda _q: _ok([])})).fetch_mmr_tiers("BTC")
