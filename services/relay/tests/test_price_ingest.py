"""POST /ingest/price：签名、时间窗、重放、非法 body、白名单、乱序，以及防重放缓存有界。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import httpx
import pytest

from contract import PriceTick
from relay.ingest import create_ingest_app
from relay.runtime import Runtime, build_runtime
from relay.testing import (
    PRICE_PATH,
    MutableClock,
    SettingsFactory,
    fixture_dir,
    price_body,
    push_block,
    push_price,
    signed_headers,
)


async def test_push_price_is_kept_in_memory_only(
    ingest_client: httpx.AsyncClient, clock: MutableClock, runtime: Runtime
) -> None:
    body = price_body(price=97_412.5, ts_ms=clock.now_ms())
    resp = await push_price(ingest_client, clock, body)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"ok": True, "block": "price", "symbol": "BTC", "changed": True}
    assert runtime.prices.get("BTC") == PriceTick(
        symbol="BTC", price=97_412.5, ts_ms=clock.now_ms()
    )
    # 价格不落盘：数据目录里没有任何价格文件
    data_dir = runtime.settings.data_dir
    assert not [p for p in data_dir.rglob("*") if p.is_file()]


async def test_contract_fixture_is_accepted(
    ingest_client: httpx.AsyncClient, clock: MutableClock, runtime: Runtime
) -> None:
    body = (fixture_dir() / "price.tick.json").read_bytes()
    expected = PriceTick.model_validate_json(body)
    assert expected.ts_ms < clock.now_ms()  # 样例时刻比测试时钟早：旧价也接受，延迟由前端判定
    assert (await push_price(ingest_client, clock, body)).status_code == 200
    assert runtime.prices.get("BTC") == expected


async def test_bad_secret_rejected(
    ingest_client: httpx.AsyncClient, clock: MutableClock, runtime: Runtime
) -> None:
    body = price_body()
    headers = signed_headers("price", body, clock.now_ms(), secret="wrong-secret")
    resp = await ingest_client.post(PRICE_PATH, content=body, headers=headers)
    assert resp.status_code == 401
    assert resp.json() == {"error": "bad_signature"}
    assert runtime.prices.get("BTC") is None


async def test_signature_bound_to_price_block_and_body(
    ingest_client: httpx.AsyncClient, clock: MutableClock, runtime: Runtime
) -> None:
    body = price_body()
    for_core = signed_headers("core", body, clock.now_ms())  # 给别的块签的名不能用来推价
    assert (await ingest_client.post(PRICE_PATH, content=body, headers=for_core)).status_code == 401
    headers = signed_headers("price", body, clock.now_ms())
    tampered = price_body(price=1.0)
    assert (
        await ingest_client.post(PRICE_PATH, content=tampered, headers=headers)
    ).status_code == 401
    assert runtime.prices.get("BTC") is None


async def test_price_signature_cannot_push_a_block(
    ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    body = price_body()
    headers = signed_headers("price", body, clock.now_ms())
    resp = await ingest_client.post("/ingest/blocks/price", content=body, headers=headers)
    assert resp.status_code == 404
    assert resp.json() == {"error": "unknown_block"}


@pytest.mark.parametrize("skew_s", [-61, 61, -3600])
async def test_timestamp_outside_window_rejected(
    ingest_client: httpx.AsyncClient, clock: MutableClock, runtime: Runtime, skew_s: int
) -> None:
    resp = await push_price(ingest_client, clock, skew_s=skew_s)
    assert resp.status_code == 401
    assert resp.json() == {"error": "bad_signature"}
    assert runtime.prices.get("BTC") is None


@pytest.mark.parametrize("skew_s", [-60, 60])
async def test_timestamp_at_window_edge_accepted(
    ingest_client: httpx.AsyncClient, clock: MutableClock, skew_s: int
) -> None:
    assert (await push_price(ingest_client, clock, skew_s=skew_s)).status_code == 200


@pytest.mark.parametrize(
    "headers",
    [{}, {"X-Timestamp": "abc", "X-Signature": "00"}, {"X-Timestamp": "1800000000"}],
)
async def test_missing_or_malformed_auth_headers(
    ingest_client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    resp = await ingest_client.post(PRICE_PATH, content=price_body(), headers=headers)
    assert resp.status_code == 401
    assert resp.json() == {"error": "bad_signature"}


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"{}",
        b"[]",
        b'{"symbol":"BTC","price":97000}',
        b'{"symbol":"BTC","price":0,"ts_ms":1800000000000}',
        b'{"symbol":"BTC","price":-1,"ts_ms":1800000000000}',
        b'{"symbol":"btc","price":97000,"ts_ms":1800000000000}',
        b'{"symbol":"BTC","price":97000,"ts_ms":-5}',
        b'{"symbol":"BTC","price":"abc","ts_ms":1800000000000}',
        b'{"symbol":"BTC","price":NaN,"ts_ms":1800000000000}',
        b'{"symbol":"BTC","price":97000,"ts_ms":1800000000000,"extra":1}',
    ],
)
async def test_invalid_body_rejected(
    ingest_client: httpx.AsyncClient, clock: MutableClock, runtime: Runtime, body: bytes
) -> None:
    resp = await push_price(ingest_client, clock, body)
    assert resp.status_code == 422
    assert resp.json() == {"error": "invalid_price"}
    assert len(runtime.prices) == 0
    assert len(runtime.price_replay_guard) == 0  # 被拒的请求不占防重放名额


async def test_tick_from_the_future_rejected(
    ingest_client: httpx.AsyncClient, clock: MutableClock, runtime: Runtime
) -> None:
    window_ms = runtime.settings.ingest_window_s * 1000
    edge = await push_price(ingest_client, clock, price_body(ts_ms=clock.now_ms() + window_ms))
    assert edge.status_code == 200
    resp = await push_price(ingest_client, clock, price_body(ts_ms=clock.now_ms() + window_ms + 1))
    assert resp.status_code == 422
    assert resp.json() == {"error": "invalid_price"}
    assert runtime.prices.get("BTC") == PriceTick(
        symbol="BTC", price=97_412.5, ts_ms=clock.now_ms() + window_ms
    )


async def test_replayed_request_cannot_roll_the_price_back(
    ingest_client: httpx.AsyncClient, clock: MutableClock, runtime: Runtime
) -> None:
    old = price_body(price=90_000.0, ts_ms=clock.now_ms())
    old_headers = signed_headers("price", old, clock.now_ms())
    assert (
        await ingest_client.post(PRICE_PATH, content=old, headers=old_headers)
    ).status_code == 200
    clock.advance(s=1)
    assert (
        await push_price(ingest_client, clock, price_body(price=91_000.0, ts_ms=clock.now_ms()))
    ).status_code == 200

    replay = await ingest_client.post(PRICE_PATH, content=old, headers=old_headers)
    assert replay.status_code == 409
    assert replay.json() == {"error": "replayed"}
    latest = runtime.prices.get("BTC")
    assert latest is not None
    assert latest.price == 91_000.0


async def test_identical_resend_is_idempotent(
    ingest_client: httpx.AsyncClient, clock: MutableClock, runtime: Runtime
) -> None:
    body = price_body(ts_ms=clock.now_ms())
    headers = signed_headers("price", body, clock.now_ms())
    first = await ingest_client.post(PRICE_PATH, content=body, headers=headers)
    again = await ingest_client.post(PRICE_PATH, content=body, headers=headers)
    assert first.json()["changed"] is True
    assert again.status_code == 200
    assert again.json()["changed"] is False
    assert len(runtime.price_replay_guard) == 1


async def test_out_of_order_tick_is_ignored(
    ingest_client: httpx.AsyncClient, clock: MutableClock, runtime: Runtime
) -> None:
    now = clock.now_ms()
    await push_price(ingest_client, clock, price_body(price=91_000.0, ts_ms=now))
    resp = await push_price(ingest_client, clock, price_body(price=90_000.0, ts_ms=now - 500))
    assert resp.status_code == 200
    assert resp.json()["changed"] is False
    assert runtime.prices.get("BTC") == PriceTick(symbol="BTC", price=91_000.0, ts_ms=now)


async def test_symbol_cap(make_settings: SettingsFactory, clock: MutableClock) -> None:
    rt = build_runtime(make_settings(price_max_symbols=1), clock)
    try:
        transport = httpx.ASGITransport(app=create_ingest_app(rt), client=("127.0.0.1", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://i") as c:
            assert (await push_price(c, clock, price_body("BTC"))).status_code == 200
            resp = await push_price(c, clock, price_body("ETH"))
            assert resp.status_code == 422
            assert resp.json() == {"error": "symbol_limit"}
            assert len(rt.prices) == 1
    finally:
        rt.close()


async def test_body_size_limit(make_settings: SettingsFactory, clock: MutableClock) -> None:
    rt = build_runtime(make_settings(price_max_body_bytes=64), clock)
    try:
        transport = httpx.ASGITransport(app=create_ingest_app(rt), client=("127.0.0.1", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://i") as c:
            body = json.dumps(
                {"symbol": "BTC", "price": 1.0, "ts_ms": 1, "pad": "x" * 100}
            ).encode()
            declared = await push_price(c, clock, body)
            assert declared.status_code == 413
            assert declared.json() == {"error": "payload_too_large"}

            async def chunks() -> AsyncIterator[bytes]:  # 分块传输：没有 Content-Length
                for i in range(0, len(body), 30):
                    yield body[i : i + 30]

            streamed = await c.post(
                PRICE_PATH, content=chunks(), headers=signed_headers("price", body, clock.now_ms())
            )
            assert streamed.status_code == 413
            assert (await push_price(c, clock)).status_code == 200  # 正常大小不受影响
    finally:
        rt.close()


async def test_ip_allowlist(make_settings: SettingsFactory, clock: MutableClock) -> None:
    rt = build_runtime(make_settings(ingest_allow_ips=("10.1.0.0/16",)), clock)
    try:
        app = create_ingest_app(rt)

        async def push_from(ip: str) -> httpx.Response:
            transport = httpx.ASGITransport(app=app, client=(ip, 1))
            async with httpx.AsyncClient(transport=transport, base_url="http://i") as c:
                body = price_body(ts_ms=clock.now_ms())
                headers = {
                    **signed_headers("price", body, clock.now_ms()),
                    "X-Forwarded-For": "10.1.2.3",  # 伪造 XFF 不能绕过白名单
                }
                return await c.post(PRICE_PATH, content=body, headers=headers)

        denied = await push_from("192.0.2.9")
        assert denied.status_code == 403
        assert denied.json() == {"error": "ip_not_allowed"}
        assert rt.prices.get("BTC") is None
        assert (await push_from("10.1.2.3")).status_code == 200
    finally:
        rt.close()


async def test_price_route_is_post_only(ingest_client: httpx.AsyncClient) -> None:
    assert (await ingest_client.get(PRICE_PATH)).status_code == 405


async def test_replay_cache_stays_bounded_over_ten_minutes_of_pushes(
    ingest_client: httpx.AsyncClient, clock: MutableClock, runtime: Runtime
) -> None:
    """每秒一条、持续 10 分钟：缓存只保留时间窗内的签名，且不占块的防重放缓存。"""
    window_s = runtime.settings.ingest_window_s
    bound = 2 * window_s + 1  # 签名寿命 2×窗口，每秒一条
    assert (await push_block(ingest_client, clock, "core")).status_code == 200
    peak = 0
    for second in range(600):
        resp = await push_price(
            ingest_client, clock, price_body(price=90_000.0 + second, ts_ms=clock.now_ms())
        )
        assert resp.status_code == 200
        assert resp.json()["changed"] is True
        peak = max(peak, len(runtime.price_replay_guard))
        clock.advance(s=1)
    assert peak <= bound
    assert len(runtime.price_replay_guard) <= bound
    assert bound < runtime.settings.ingest_price_replay_cache_size  # 默认容量留有余量
    assert len(runtime.replay_guard) == 1  # 块的防重放缓存里只有那一个块的签名
    assert len(runtime.prices) == 1
    latest = runtime.prices.get("BTC")
    assert latest is not None
    assert latest.price == 90_599.0


async def test_replay_cache_capacity_is_a_hard_cap(
    make_settings: SettingsFactory, clock: MutableClock
) -> None:
    """同一秒内的突发推送（时间窗清理不掉）也不会让缓存超过配置的容量。"""
    rt = build_runtime(make_settings(ingest_price_replay_cache_size=8), clock)
    try:
        transport = httpx.ASGITransport(app=create_ingest_app(rt), client=("127.0.0.1", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://i") as c:
            for n in range(50):
                body = price_body(price=90_000.0 + n, ts_ms=clock.now_ms() + n)
                assert (await push_price(c, clock, body)).status_code == 200
            assert len(rt.price_replay_guard) == 8
    finally:
        rt.close()
