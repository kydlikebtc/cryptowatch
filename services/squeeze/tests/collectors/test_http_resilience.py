"""HTTP 客户端的故障面：与标的无关的 4xx、非传输类 httpx 异常、主机级限流熔断、健康过期。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
import pytest
import respx

from squeeze.collectors.errors import (
    CollectorError,
    HttpRequestError,
    HttpStatusError,
    RateLimitedError,
)
from squeeze.collectors.health import HealthTracker
from squeeze.collectors.http import HttpClient, RetryPolicy
from squeeze.collectors.ratelimit import TokenBucket

BASE = "https://api.example.test"
URL = f"{BASE}/v1/thing"
OTHER = "https://other.example.test/v1/thing"
NOW = 1_797_650_200_000


@dataclass
class TickClock:
    """可手动推进的测试时钟。"""

    ms: int = NOW

    def now_ms(self) -> int:
        return self.ms


def _client(
    http: httpx.AsyncClient,
    sleep: Any,
    *,
    clock: TickClock | None = None,
    max_retries: int = 2,
    fail_threshold: int = 1,
    stale_after_ms: int | None = None,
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
        limiters={"default": TokenBucket(1e9, 1e9), "data": TokenBucket(1e9, 1e9)},
        max_concurrency=4,
        clock=clock or TickClock(),
        health=HealthTracker(
            "test.rest", fail_threshold=fail_threshold, stale_after_ms=stale_after_ms
        ),
        sleep=sleep,
    )


# ---------------------------------------------------------------- C-01 / R-02：4xx 与健康


@respx.mock
@pytest.mark.parametrize("status", [401, 403, 451])
async def test_host_level_4xx_degrades_health_after_a_success(fake_sleep: Any, status: int) -> None:
    respx.get(f"{BASE}/v1/ok").respond(json={})
    blocked = respx.get(URL).respond(status, text="Forbidden")
    async with httpx.AsyncClient() as http:
        client = _client(http, fake_sleep)
        await client.get_json(f"{BASE}/v1/ok", group="default")
        with pytest.raises(HttpStatusError) as exc:
            await client.get_json(URL, group="default")
        health = client.health()
    assert blocked.call_count == 1  # 重试没有意义
    assert exc.value.status == status
    assert health.ok is False
    assert health.error is not None
    assert str(status) in health.error
    assert health.last_ok_ms == NOW


@respx.mock
async def test_first_request_403_reports_the_real_error(fake_sleep: Any) -> None:
    respx.get(URL).respond(403)
    async with httpx.AsyncClient() as http:
        client = _client(http, fake_sleep)
        with pytest.raises(HttpStatusError):
            await client.get_json(URL, group="default")
        health = client.health()
    assert health.ok is False
    assert health.error is not None
    assert "403" in health.error
    assert "尚未发出请求" not in health.error


@respx.mock
@pytest.mark.parametrize("status", [400, 404])
async def test_per_symbol_4xx_does_not_degrade_health(fake_sleep: Any, status: int) -> None:
    respx.get(f"{BASE}/v1/ok").respond(json={})
    respx.get(URL).respond(status, json={"code": -1121, "msg": "Invalid symbol."})
    async with httpx.AsyncClient() as http:
        client = _client(http, fake_sleep)
        await client.get_json(f"{BASE}/v1/ok", group="default")
        with pytest.raises(HttpStatusError):
            await client.get_json(URL, group="default")
        assert client.health().ok is True


@respx.mock
async def test_health_failures_are_tracked_per_group(fake_sleep: Any) -> None:
    """统计端点整组 403，行情端点正常：健康必须翻成不可用，而不是被行情的成功清零。"""
    respx.get(f"{BASE}/v1/ok").respond(json={})
    respx.get(URL).respond(403)
    async with httpx.AsyncClient() as http:
        client = _client(http, fake_sleep, fail_threshold=3)
        for _ in range(3):
            with pytest.raises(HttpStatusError):
                await client.get_json(URL, group="data")
            await client.get_json(f"{BASE}/v1/ok", group="default")
        health = client.health()
    assert health.ok is False
    assert health.error is not None
    assert health.error.startswith("data: ")


@respx.mock
async def test_health_turns_stale_when_no_recent_success(fake_sleep: Any) -> None:
    respx.get(URL).respond(json={})
    clock = TickClock()
    async with httpx.AsyncClient() as http:
        client = _client(http, fake_sleep, clock=clock, stale_after_ms=900_000)
        await client.get_json(URL, group="default")
        assert client.health().ok is True
        clock.ms += 900_001
        assert client.health().ok is False


# ---------------------------------------------------------------- R-11：其它 httpx 异常


@respx.mock
async def test_decoding_error_is_retried_and_becomes_collector_error(fake_sleep: Any) -> None:
    # 代理返回损坏的 gzip 响应体时 httpx 在读响应阶段抛 DecodingError（不是 TransportError）。
    route = respx.get(URL).mock(side_effect=httpx.DecodingError("incorrect header check"))
    async with httpx.AsyncClient() as http:
        client = _client(http, fake_sleep)
        with pytest.raises(HttpRequestError) as exc:
            await client.get_json(URL, group="default")
        health = client.health()
    assert isinstance(exc.value, CollectorError)
    assert route.call_count == 3
    assert health.ok is False
    assert health.error is not None
    assert "DecodingError" in health.error


# ---------------------------------------------------------------- R-03：主机级熔断


@respx.mock
async def test_long_ban_short_circuits_later_requests_to_the_same_host(fake_sleep: Any) -> None:
    banned = respx.get(URL).respond(418, headers={"Retry-After": "7200"})
    other = respx.get(OTHER).respond(json={})
    clock = TickClock()
    async with httpx.AsyncClient() as http:
        client = _client(http, fake_sleep, clock=clock)
        with pytest.raises(RateLimitedError):
            await client.get_json(URL, group="default")
        for _ in range(5):
            with pytest.raises(RateLimitedError) as exc:
                await client.get_json(f"{BASE}/v1/another", group="default")
        assert banned.call_count == 1  # 封禁期内同主机不再出网
        assert exc.value.status == 418
        assert exc.value.retry_after_s == pytest.approx(7200.0)
        assert client.health().ok is False
        await client.get_json(OTHER, group="default")  # 别的主机不受影响
        assert other.call_count == 1
    assert fake_sleep.calls == []


@respx.mock
async def test_ban_expires_with_the_clock(fake_sleep: Any) -> None:
    route = respx.get(URL)
    route.side_effect = [
        httpx.Response(418, headers={"Retry-After": "7200"}),
        httpx.Response(200, json={"ok": 1}),
    ]
    clock = TickClock()
    async with httpx.AsyncClient() as http:
        client = _client(http, fake_sleep, clock=clock)
        with pytest.raises(RateLimitedError):
            await client.get_json(URL, group="default")
        clock.ms += 7_200_000
        assert await client.get_json(URL, group="default") == {"ok": 1}
    assert route.call_count == 2


@respx.mock
async def test_short_block_makes_other_requests_wait_instead_of_hitting_the_host(
    fake_sleep: Any,
) -> None:
    route = respx.get(URL)
    route.side_effect = [
        httpx.Response(429, headers={"Retry-After": "5"}),
        httpx.Response(200, json={"ok": 1}),
    ]
    clock = TickClock()
    async with httpx.AsyncClient() as http:
        client = _client(http, fake_sleep, clock=clock, max_retries=0)
        with pytest.raises(RateLimitedError):
            await client.get_json(URL, group="default")
        clock.ms += 2_000
        assert await client.get_json(URL, group="default") == {"ok": 1}
    assert fake_sleep.calls == [pytest.approx(3.0)]


@respx.mock
async def test_own_retry_after_wait_is_not_doubled(fake_sleep: Any) -> None:
    """自己已经按 Retry-After 等过的请求，重试时不再为同一个封禁期多等一次。"""
    route = respx.get(URL)
    route.side_effect = [
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(200, json={"ok": True}),
    ]
    async with httpx.AsyncClient() as http:
        assert await _client(http, fake_sleep).get_json(URL, group="default") == {"ok": True}
    assert fake_sleep.calls == [7.0]
