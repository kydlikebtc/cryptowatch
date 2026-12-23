"""GET /api/price?symbol=：未登录 401、无数据 503、有数据 200。"""

from __future__ import annotations

import httpx
import pytest

from relay.runtime import Runtime
from relay.testing import MutableClock, issue_code, login, price_body, push_price


@pytest.fixture
async def authed(client: httpx.AsyncClient, runtime: Runtime) -> httpx.AsyncClient:
    assert (await login(client, issue_code(runtime).plaintext)).status_code == 204
    return client


async def test_requires_login(
    client: httpx.AsyncClient, ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    await push_price(ingest_client, clock)
    resp = await client.get("/api/price", params={"symbol": "BTC"})
    assert resp.status_code == 401
    assert resp.json() == {"error": "unauthorized"}
    # 参数不合法也先看登录态，不向未登录者泄露任何信息
    assert (await client.get("/api/price")).status_code == 401


async def test_no_data_is_503(authed: httpx.AsyncClient) -> None:
    resp = await authed.get("/api/price", params={"symbol": "BTC"})
    assert resp.status_code == 503
    assert resp.json() == {"error": "no_data"}


async def test_returns_latest_price(
    authed: httpx.AsyncClient, ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    await push_price(ingest_client, clock, price_body(price=90_000.0, ts_ms=clock.now_ms()))
    clock.advance(s=1)
    await push_price(ingest_client, clock, price_body(price=90_010.5, ts_ms=clock.now_ms()))
    resp = await authed.get("/api/price", params={"symbol": "BTC"})
    assert resp.status_code == 200
    assert resp.json() == {"symbol": "BTC", "price": 90_010.5, "ts_ms": clock.now_ms()}
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["content-type"].startswith("application/json")


async def test_symbol_is_case_insensitive_and_other_symbols_have_no_data(
    authed: httpx.AsyncClient, ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    await push_price(ingest_client, clock)
    assert (await authed.get("/api/price", params={"symbol": "btc"})).status_code == 200
    other = await authed.get("/api/price", params={"symbol": "ETH"})
    assert other.status_code == 503
    assert other.json() == {"error": "no_data"}


@pytest.mark.parametrize("query", ["", "?symbol=", "?symbol=BTC-USDT", "?symbol=" + "A" * 21])
async def test_bad_symbol_is_400(authed: httpx.AsyncClient, query: str) -> None:
    resp = await authed.get(f"/api/price{query}")
    assert resp.status_code == 400
    assert resp.json() == {"error": "bad_symbol"}


async def test_price_is_not_a_block(
    authed: httpx.AsyncClient, ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    await push_price(ingest_client, clock)
    assert (await authed.get("/api/blocks/price")).status_code == 404
