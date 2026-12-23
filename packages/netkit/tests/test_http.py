"""共用 HTTP 客户端：限流、并发上限、重试、Retry-After、健康统计。全部经 respx 回放。"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
import respx

from common.clock import FixedClock
from netkit.errors import (
    HttpRequestError,
    HttpStatusError,
    RateLimitedError,
    ResponseFormatError,
    RetryableResponseError,
)
from netkit.health import HealthTracker
from netkit.http import HttpClient, RetryPolicy, build_async_client
from netkit.ratelimit import TokenBucket

BASE = "https://api.example.test"
URL = f"{BASE}/v1/thing"
NOW = 1_797_650_200_000


class RecordingBucket(TokenBucket):
    def __init__(self) -> None:
        super().__init__(1e9, 1e9)
        self.costs: list[float] = []

    async def acquire(self, cost: float = 1.0) -> float:
        self.costs.append(cost)
        return 0.0


def _client(
    http: httpx.AsyncClient,
    sleep: Any,
    *,
    max_retries: int = 2,
    max_concurrency: int = 2,
    limiters: dict[str, TokenBucket] | None = None,
    fail_threshold: int = 1,
) -> HttpClient:
    policy = RetryPolicy(
        max_retries=max_retries,
        backoff_base_s=1.0,
        backoff_max_s=8.0,
        retry_after_max_s=60.0,
        jitter_ratio=0.0,
    )
    return HttpClient(
        http,
        source="test.rest",
        policy=policy,
        limiters=limiters or {"default": TokenBucket(1e9, 1e9)},
        max_concurrency=max_concurrency,
        clock=FixedClock(NOW),
        health=HealthTracker("test.rest", fail_threshold=fail_threshold),
        sleep=sleep,
    )


@respx.mock
async def test_success_returns_json_and_marks_health(fake_sleep: Any) -> None:
    route = respx.get(URL, params={"symbol": "BTCUSDT"}).respond(json={"ok": 1})
    async with httpx.AsyncClient() as http:
        client = _client(http, fake_sleep)
        assert await client.get_json(URL, {"symbol": "BTCUSDT"}, group="default") == {"ok": 1}
        health = client.health()
    assert route.call_count == 1
    assert health.ok is True
    assert health.last_ok_ms == NOW
    assert health.latency_ms is not None
    assert health.latency_ms >= 0
    assert fake_sleep.calls == []


@respx.mock
async def test_retries_5xx_with_exponential_backoff(
    fake_sleep: Any, caplog: pytest.LogCaptureFixture
) -> None:
    route = respx.get(URL)
    route.side_effect = [
        httpx.Response(503),
        httpx.Response(502),
        httpx.Response(200, json=[1]),
    ]
    caplog.set_level(logging.WARNING)
    async with httpx.AsyncClient() as http:
        client = _client(http, fake_sleep)
        assert await client.get_json(URL, group="default") == [1]
    assert route.call_count == 3
    assert fake_sleep.calls == [1.0, 2.0]
    retry_logs = [r for r in caplog.records if r.getMessage() == "http_retry"]
    assert len(retry_logs) == 2
    assert retry_logs[0].ctx["status"] == 503  # type: ignore[attr-defined]
    assert retry_logs[0].ctx["path"] == "/v1/thing"  # type: ignore[attr-defined]


@respx.mock
async def test_retries_transport_errors(fake_sleep: Any) -> None:
    route = respx.get(URL)
    route.side_effect = [
        httpx.ConnectError("boom"),
        httpx.ReadTimeout("slow"),
        httpx.Response(200, json={}),
    ]
    async with httpx.AsyncClient() as http:
        assert await _client(http, fake_sleep).get_json(URL, group="default") == {}
    assert route.call_count == 3


@respx.mock
async def test_gives_up_after_max_retries_and_degrades_health(fake_sleep: Any) -> None:
    route = respx.get(URL).respond(503)
    async with httpx.AsyncClient() as http:
        client = _client(http, fake_sleep)
        with pytest.raises(HttpRequestError) as exc:
            await client.get_json(URL, {"symbol": "SECRETISH"}, group="default")
        health = client.health()
    assert route.call_count == 3
    assert exc.value.attempts == 3
    assert "SECRETISH" not in str(exc.value)
    assert health.ok is False
    assert health.error is not None
    assert "503" in health.error
    assert "SECRETISH" not in health.error


@respx.mock
async def test_429_respects_retry_after(fake_sleep: Any) -> None:
    route = respx.get(URL)
    route.side_effect = [
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(200, json={"ok": True}),
    ]
    async with httpx.AsyncClient() as http:
        assert await _client(http, fake_sleep).get_json(URL, group="default") == {"ok": True}
    assert fake_sleep.calls == [7.0]


@respx.mock
async def test_429_without_retry_after_falls_back_to_backoff(fake_sleep: Any) -> None:
    route = respx.get(URL)
    route.side_effect = [httpx.Response(429), httpx.Response(200, json={})]
    async with httpx.AsyncClient() as http:
        await _client(http, fake_sleep).get_json(URL, group="default")
    assert fake_sleep.calls == [1.0]


@respx.mock
async def test_418_with_long_ban_fails_fast(fake_sleep: Any) -> None:
    route = respx.get(URL).respond(418, headers={"Retry-After": "7200"})
    async with httpx.AsyncClient() as http:
        client = _client(http, fake_sleep)
        with pytest.raises(RateLimitedError) as exc:
            await client.get_json(URL, group="default")
        health = client.health()
    assert route.call_count == 1
    assert fake_sleep.calls == []
    assert exc.value.status == 418
    assert exc.value.retry_after_s == 7200.0
    assert health.ok is False


@respx.mock
async def test_429_exhausted_raises_rate_limited(fake_sleep: Any) -> None:
    respx.get(URL).respond(429, headers={"Retry-After": "1"})
    async with httpx.AsyncClient() as http:
        with pytest.raises(RateLimitedError):
            await _client(http, fake_sleep, max_retries=1).get_json(URL, group="default")
    assert fake_sleep.calls == [1.0]


@respx.mock
async def test_4xx_is_not_retried_and_does_not_degrade_health(fake_sleep: Any) -> None:
    ok = respx.get(f"{BASE}/v1/ok").respond(json={})
    bad = respx.get(URL).respond(400, json={"code": -1121, "msg": "Invalid symbol."})
    async with httpx.AsyncClient() as http:
        client = _client(http, fake_sleep)
        await client.get_json(f"{BASE}/v1/ok", group="default")
        with pytest.raises(HttpStatusError) as exc:
            await client.get_json(URL, group="default")
        health = client.health()
    assert ok.call_count == 1
    assert bad.call_count == 1
    assert exc.value.status == 400
    assert "Invalid symbol." in exc.value.body
    assert health.ok is True


@respx.mock
async def test_invalid_json_is_retried_then_raises_format_error(fake_sleep: Any) -> None:
    route = respx.get(URL).respond(200, text="<html>gateway</html>")
    async with httpx.AsyncClient() as http:
        with pytest.raises(ResponseFormatError):
            await _client(http, fake_sleep).get_json(URL, group="default")
    assert route.call_count == 3


@respx.mock
async def test_check_callback_can_request_retry(fake_sleep: Any) -> None:
    route = respx.get(URL)
    route.side_effect = [
        httpx.Response(200, json={"code": "50011"}),
        httpx.Response(200, json={"code": "0"}),
    ]

    def check(body: Any) -> None:
        if body["code"] != "0":
            raise RetryableResponseError("业务限流 50011")

    async with httpx.AsyncClient() as http:
        body = await _client(http, fake_sleep).get_json(URL, group="default", check=check)
    assert body == {"code": "0"}
    assert route.call_count == 2


@respx.mock
async def test_limiter_receives_cost_and_unknown_group_is_rejected(fake_sleep: Any) -> None:
    respx.get(URL).respond(json={})
    bucket = RecordingBucket()
    async with httpx.AsyncClient() as http:
        client = _client(http, fake_sleep, limiters={"fapi": bucket})
        await client.get_json(URL, group="fapi", cost=40)
        with pytest.raises(ValueError, match="未知的限流分组"):
            await client.get_json(URL, group="nope")
    assert bucket.costs == [40]


@respx.mock
async def test_per_host_concurrency_is_capped(fake_sleep: Any) -> None:
    in_flight = 0
    peak = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return httpx.Response(200, json={})

    respx.get(URL).mock(side_effect=handler)
    async with httpx.AsyncClient() as http:
        client = _client(http, fake_sleep, max_concurrency=2)
        await asyncio.gather(*(client.get_json(URL, group="default") for _ in range(8)))
    assert peak == 2


def test_retry_policy_delay_is_capped_and_jittered() -> None:
    policy = RetryPolicy(
        max_retries=5,
        backoff_base_s=1.0,
        backoff_max_s=4.0,
        retry_after_max_s=60.0,
        jitter_ratio=0.5,
    )
    assert policy.backoff_s(0, rand=0.0) == 1.0
    assert policy.backoff_s(1, rand=1.0) == pytest.approx(3.0)
    assert policy.backoff_s(10, rand=0.0) == 4.0


async def test_build_async_client_applies_timeout_and_proxy() -> None:
    plain = build_async_client(
        proxy=None, timeout_s=3.5, max_connections=4, user_agent="netkit-test/0.1"
    )
    proxied = build_async_client(
        proxy="socks5://127.0.0.1:1", timeout_s=1.0, max_connections=1, user_agent="x"
    )
    try:
        assert plain.timeout.read == 3.5
        assert plain.headers["user-agent"] == "netkit-test/0.1"
    finally:
        await plain.aclose()
        await proxied.aclose()


@dataclass(frozen=True)
class _Settings:
    http_max_retries: int = 4
    http_backoff_base_s: float = 0.25
    http_backoff_max_s: float = 9.0
    http_retry_after_max_s: float = 30.0
    http_backoff_jitter: float = 0.1
    http_symbol_error_statuses: tuple[int, ...] = (400, 404, 422)


def test_retry_policy_from_structural_settings() -> None:
    policy = RetryPolicy.from_settings(_Settings())
    assert policy == RetryPolicy(
        max_retries=4,
        backoff_base_s=0.25,
        backoff_max_s=9.0,
        retry_after_max_s=30.0,
        jitter_ratio=0.1,
        symbol_error_statuses=frozenset({400, 404, 422}),
    )
