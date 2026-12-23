"""Hyperliquid 采集器：用录制的 metaAndAssetCtxs 响应经 respx 回放。"""

from __future__ import annotations

import copy
import json
from typing import Any

import httpx
import pytest
import respx

from common.clock import FixedClock
from market.collectors.alt import HyperliquidCollector, build_hyperliquid_collector
from market.config import Settings
from market.ports import Collector, HlCollector
from netkit import ExchangeApiError, HttpRequestError, RateLimitedError, ResponseFormatError

URL = "https://api.hyperliquid.xyz/info"
NOW_MS = 1_797_658_722_000  # 与 conftest 的固定时钟一致


@pytest.fixture
def body(load_fixture: Any) -> Any:
    return load_fixture("hyperliquid", "metaAndAssetCtxs")


@pytest.fixture
async def collector(settings: Settings, clock: FixedClock, fake_sleep: Any) -> Any:
    built = build_hyperliquid_collector(settings, clock=clock, sleep=fake_sleep)
    yield built
    await built.aclose()


def test_implements_ports(collector: HyperliquidCollector) -> None:
    assert isinstance(collector, HlCollector)
    assert isinstance(collector, Collector)
    assert collector.venue == "hyperliquid"


@respx.mock
async def test_fetch_asset_ctx_btc(collector: HyperliquidCollector, body: Any) -> None:
    route = respx.post(URL).respond(json=body)
    ctx = await collector.fetch_asset_ctx("BTC")

    request = route.calls.last.request
    assert request.method == "POST"
    assert json.loads(request.content) == {"type": "metaAndAssetCtxs"}
    assert request.headers["content-type"] == "application/json"
    assert request.url.query == b""

    assert ctx.symbol == "BTC"
    assert ctx.ts_ms == NOW_MS
    assert ctx.mark_price == 46973.0
    assert ctx.oracle_price == 46986.8
    assert ctx.mid_price == 46972.5
    assert ctx.oi_base == pytest.approx(47140.85144)  # 原始值：多空两侧之和
    # 接口给的是每小时费率的小数：0.0000125 → 0.00125%/小时 → 8 小时等效 0.01%。
    assert ctx.funding_rate_pct == pytest.approx(0.00125)
    assert ctx.day_volume_usd == pytest.approx(3536863948.6802973747)


@respx.mock
async def test_generic_snapshots(collector: HyperliquidCollector, body: Any) -> None:
    respx.post(URL).respond(json=body)
    ctx = await collector.fetch_asset_ctx("BTC")
    funding, oi, prices = ctx.to_funding(), ctx.to_oi(), ctx.to_prices()
    assert funding.interval_h == 1.0
    assert funding.rate_8h_pct == pytest.approx(0.01)
    # 通用快照是单边口径：接口给的多空两侧之和 ÷ 2
    assert oi.oi_base == pytest.approx(47140.85144 / 2)
    assert oi.oi_usd == pytest.approx(47140.85144 / 2 * 46973.0)
    assert (prices.mark_price, prices.index_price) == (46973.0, 46986.8)


@respx.mock
async def test_picks_symbol_by_universe_index(collector: HyperliquidCollector, body: Any) -> None:
    respx.post(URL).respond(json=body)
    names = [entry["name"] for entry in body[0]["universe"]]
    sol = await collector.fetch_asset_ctx("SOL")
    assert sol.mark_price == float(body[1][names.index("SOL")]["markPx"])


@respx.mock
async def test_null_mid_price_is_none(collector: HyperliquidCollector, body: Any) -> None:
    patched = copy.deepcopy(body)
    patched[1][0] = {**patched[1][0], "midPx": None, "impactPxs": None, "dayNtlVlm": None}
    respx.post(URL).respond(json=patched)
    ctx = await collector.fetch_asset_ctx("BTC")
    assert ctx.mid_price is None
    assert ctx.day_volume_usd is None
    assert ctx.to_prices().last_price is None


@respx.mock
async def test_unknown_symbol(collector: HyperliquidCollector, body: Any) -> None:
    respx.post(URL).respond(json=body)
    with pytest.raises(ExchangeApiError, match="NOPE") as excinfo:
        await collector.fetch_asset_ctx("NOPE")
    assert excinfo.value.code == "unknown_symbol"


@respx.mock
async def test_delisted_symbol_is_rejected(collector: HyperliquidCollector, body: Any) -> None:
    respx.post(URL).respond(json=body)
    with pytest.raises(ExchangeApiError) as excinfo:
        await collector.fetch_asset_ctx("MATIC")
    assert excinfo.value.code == "delisted"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda b: {"universe": []},
        lambda b: [b[0]],
        lambda b: [b[0], [None, *b[1][1:]]],
        lambda b: [{"universe": "x"}, b[1]],
        lambda b: [b[0], [{**b[1][0], "markPx": "abc"}, *b[1][1:]]],
        lambda b: [b[0], [{**b[1][0], "openInterest": None}, *b[1][1:]]],
        lambda b: [b[0], [{**b[1][0], "funding": "nan"}, *b[1][1:]]],
        lambda b: [b[0], [{**b[1][0], "oraclePx": "0"}, *b[1][1:]]],
        lambda b: [b[0], b[1][:2]],
        lambda b: [{"universe": [3]}, b[1]],
    ],
)
@respx.mock
async def test_malformed_body(collector: HyperliquidCollector, body: Any, mutate: Any) -> None:
    respx.post(URL).respond(json=mutate(copy.deepcopy(body)))
    with pytest.raises(ResponseFormatError):
        await collector.fetch_asset_ctx("BTC")


@respx.mock
async def test_retries_5xx_then_succeeds(
    collector: HyperliquidCollector, body: Any, fake_sleep: Any
) -> None:
    route = respx.post(URL).mock(side_effect=[httpx.Response(502), httpx.Response(200, json=body)])
    ctx = await collector.fetch_asset_ctx("BTC")
    assert ctx.mark_price == 46973.0
    assert route.call_count == 2
    assert collector.health().ok is True


@respx.mock
async def test_failure_marks_health(collector: HyperliquidCollector) -> None:
    respx.post(URL).mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(HttpRequestError):
        await collector.fetch_asset_ctx("BTC")
    health = collector.health()
    assert health.source == "hyperliquid.rest"
    assert health.ok is False


@respx.mock
async def test_rate_limited(collector: HyperliquidCollector) -> None:
    respx.post(URL).respond(status_code=429, headers={"Retry-After": "600"})
    with pytest.raises(RateLimitedError):
        await collector.fetch_asset_ctx("BTC")


@respx.mock
async def test_health_ok_after_success(collector: HyperliquidCollector, body: Any) -> None:
    assert collector.health().ok is False  # 尚未发出请求
    respx.post(URL).respond(json=body)
    await collector.fetch_asset_ctx("BTC")
    health = collector.health()
    assert (health.ok, health.last_ok_ms, health.error) == (True, NOW_MS, None)


async def test_aclose_is_idempotent(settings: Settings, clock: FixedClock) -> None:
    built = build_hyperliquid_collector(settings, clock=clock)
    await built.aclose()
    await built.aclose()


@pytest.mark.parametrize("symbol", ["", "btc", "BTC USD", "xyz:BTC"])
async def test_rejects_bad_symbol(collector: HyperliquidCollector, symbol: str) -> None:
    with pytest.raises(ValueError, match="symbol"):
        await collector.fetch_asset_ctx(symbol)
