"""交易所采集器：币安与 OKX 的 `ExchangeCollector` 实现，以及共用的 HTTP 客户端。

用法::

    from squeeze.collectors import CollectorSettings, build_binance_collector

    collector = build_binance_collector(CollectorSettings())
    try:
        universe = await collector.fetch_universe()
    finally:
        await collector.aclose()
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import httpx

from common.clock import Clock, SystemClock
from squeeze.collectors import binance as _binance
from squeeze.collectors import okx as _okx
from squeeze.collectors.binance import BinanceCollector
from squeeze.collectors.config import CollectorSettings
from squeeze.collectors.errors import (
    CollectorError,
    ExchangeApiError,
    HttpRequestError,
    HttpStatusError,
    RateLimitedError,
    ResponseFormatError,
)
from squeeze.collectors.health import HealthTracker
from squeeze.collectors.http import HttpClient, RetryPolicy, build_async_client
from squeeze.collectors.okx import OkxCollector
from squeeze.collectors.ratelimit import TokenBucket

__all__ = [
    "BinanceCollector",
    "CollectorError",
    "CollectorSettings",
    "ExchangeApiError",
    "HttpRequestError",
    "HttpStatusError",
    "OkxCollector",
    "RateLimitedError",
    "ResponseFormatError",
    "build_binance_collector",
    "build_okx_collector",
]

Sleep = Callable[[float], Awaitable[None]]


def _http(
    settings: CollectorSettings,
    *,
    source: str,
    limiters: dict[str, TokenBucket],
    max_concurrency: int,
    clock: Clock,
    client: httpx.AsyncClient | None,
    sleep: Sleep,
) -> HttpClient:
    return HttpClient(
        client if client is not None else build_async_client(settings),
        source=source,
        policy=RetryPolicy.from_settings(settings),
        limiters=limiters,
        max_concurrency=max_concurrency,
        clock=clock,
        health=HealthTracker(
            source,
            fail_threshold=settings.http_health_fail_threshold,
            stale_after_ms=settings.health_stale_ms,
        ),
        sleep=sleep,
    )


def build_binance_collector(
    settings: CollectorSettings | None = None,
    *,
    clock: Clock | None = None,
    client: httpx.AsyncClient | None = None,
    sleep: Sleep = asyncio.sleep,
) -> BinanceCollector:
    """组装币安采集器。`client` 缺省时按配置新建（含代理）；采集器负责在 `aclose()` 时关闭它。"""
    s = settings if settings is not None else CollectorSettings()
    resolved_clock = clock if clock is not None else SystemClock()
    limiters = {
        _binance.GROUP_FAPI: TokenBucket(
            s.binance_weight_per_s, s.binance_weight_burst, sleep=sleep
        ),
        _binance.GROUP_DATA: TokenBucket(s.binance_data_rps, s.binance_data_burst, sleep=sleep),
        _binance.GROUP_SPOT: TokenBucket(
            s.binance_spot_weight_per_s, s.binance_spot_weight_burst, sleep=sleep
        ),
    }
    http = _http(
        s,
        source="binance.rest",
        limiters=limiters,
        max_concurrency=s.binance_max_concurrency,
        clock=resolved_clock,
        client=client,
        sleep=sleep,
    )
    return BinanceCollector(http, s, resolved_clock)


def build_okx_collector(
    settings: CollectorSettings | None = None,
    *,
    clock: Clock | None = None,
    client: httpx.AsyncClient | None = None,
    sleep: Sleep = asyncio.sleep,
) -> OkxCollector:
    """组装 OKX 采集器。`client` 缺省时按配置新建（含代理）；采集器负责在 `aclose()` 时关闭它。"""
    s = settings if settings is not None else CollectorSettings()
    resolved_clock = clock if clock is not None else SystemClock()
    limiters = {
        _okx.GROUP_PUBLIC: TokenBucket(s.okx_public_rps, s.okx_public_burst, sleep=sleep),
        _okx.GROUP_RUBIK: TokenBucket(s.okx_rubik_rps, s.okx_rubik_burst, sleep=sleep),
    }
    http = _http(
        s,
        source="okx.rest",
        limiters=limiters,
        max_concurrency=s.okx_max_concurrency,
        clock=resolved_clock,
        client=client,
        sleep=sleep,
    )
    return OkxCollector(http, s, resolved_clock)
