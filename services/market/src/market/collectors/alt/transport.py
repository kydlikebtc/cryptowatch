"""alt 采集器的 HTTP 组装：按 `Settings` 建好带限流 / 重试 / 健康统计的 `netkit.HttpClient`。

`netkit.HttpClient` 只做 GET；Hyperliquid 的 info 接口只接受 POST + JSON 请求体，
所以这里提供 `PostJsonClient`：把 `HttpClient` 发出的 `get(url, params=...)` 改成
`POST url`、`params` 作为 JSON 请求体，从而原样复用限流、重试、主机熔断与健康统计。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import httpx

from common.clock import Clock
from market.config import Settings
from netkit import (
    HealthTracker,
    HttpClient,
    RenewingClient,
    RetryPolicy,
    TokenBucket,
    build_async_client,
)

__all__ = ["PostJsonClient", "Sleep", "build_http"]

Sleep = Callable[[float], Awaitable[None]]


class PostJsonClient(RenewingClient):
    """`get()` 实际发 POST 的客户端：查询参数改作 JSON 请求体（只读查询型的 POST 接口用）。"""

    async def get(
        self, url: httpx.URL | str, *, params: Any = None, **kwargs: Any
    ) -> httpx.Response:
        payload = dict(params) if params is not None else {}
        return await self.post(url, json=payload, **kwargs)


def _new_client(settings: Settings, max_connections: int, *, post_json: bool) -> httpx.AsyncClient:
    if not post_json:
        return build_async_client(
            proxy=settings.http_proxy,
            timeout_s=settings.http_timeout_s,
            max_connections=max_connections,
            user_agent=settings.http_user_agent,
        )
    return PostJsonClient(
        proxy=settings.http_proxy,
        timeout=httpx.Timeout(settings.http_timeout_s),
        limits=httpx.Limits(
            max_connections=max_connections, max_keepalive_connections=max_connections
        ),
        headers={"User-Agent": settings.http_user_agent},
    )


def build_http(
    settings: Settings,
    clock: Clock,
    *,
    source: str,
    limiters: Mapping[str, TokenBucket],
    max_concurrency: int,
    cycle_s: int,
    sleep: Sleep,
    post_json: bool = False,
) -> HttpClient:
    """组装一个数据源的 `HttpClient`。

    Args:
        source: 健康数据源名，如 "deribit.rest"。
        limiters: 限流分组 → 令牌桶。
        max_concurrency: 每主机并发上限（同时作为连接池上限）。
        cycle_s: 该数据源的采集周期，秒；健康「过旧」的判定按它的倍数算。
        post_json: True 时请求以 POST + JSON 请求体发出（见 `PostJsonClient`）。
    """
    health = HealthTracker(
        source,
        fail_threshold=settings.http_health_fail_threshold,
        stale_after_ms=settings.health_stale_ms(cycle_s),
    )
    return HttpClient(
        _new_client(settings, max_concurrency, post_json=post_json),
        source=source,
        policy=RetryPolicy.from_settings(settings),
        limiters=limiters,
        max_concurrency=max_concurrency,
        clock=clock,
        health=health,
        sleep=sleep,
    )
