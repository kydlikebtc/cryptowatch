"""组装四所 REST 采集器：HTTP 客户端（代理、超时）、限流、重试策略、健康统计。

用法::

    from market.collectors.cex.factory_rest import build_binance_rest

    collector = build_binance_rest(settings)
    try:
        bars = await collector.fetch_klines_1m("perp", "BTC", start_ms, end_ms)
    finally:
        await collector.aclose()
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

import httpx

from common.clock import Clock, SystemClock
from market.collectors.cex import binance_coinm_rest, binance_rest, coinbase_rest
from market.collectors.cex.binance_coinm_rest import BinanceCoinmRestCollector
from market.collectors.cex.binance_parse_rest import depth_weight
from market.collectors.cex.binance_rest import BinanceRestCollector
from market.collectors.cex.bybit_rest import BybitRestCollector
from market.collectors.cex.coinbase_rest import CoinbaseRestCollector
from market.collectors.cex.common_rest import RestBase
from market.collectors.cex.okx_rest import OkxRestCollector
from market.collectors.cex.options_rest import DEFAULT_REST_OPTIONS, CexRestOptions
from market.config import VenueLimit
from netkit import (
    DEFAULT_GROUP,
    HealthTracker,
    HttpClient,
    HttpSettings,
    RetryPolicy,
    TokenBucket,
    build_async_client,
)

__all__ = [
    "RestSettings",
    "Sleep",
    "build_binance_coinm_rest",
    "build_binance_rest",
    "build_bybit_rest",
    "build_cex_rest_collectors",
    "build_coinbase_rest",
    "build_okx_rest",
]

Sleep = Callable[[float], Awaitable[None]]


class RestSettings(HttpSettings, Protocol):
    """工厂需要的配置字段；`market.config.Settings` 满足它。"""

    @property
    def http_proxy(self) -> str | None: ...
    @property
    def http_timeout_s(self) -> float: ...
    @property
    def http_user_agent(self) -> str: ...
    @property
    def http_health_fail_threshold(self) -> int: ...

    def limit_for(self, source: str) -> VenueLimit: ...

    def health_stale_ms(self, interval_s: int | None = None) -> int: ...


@dataclass(frozen=True, slots=True)
class _Deps:
    """各工厂共用的可注入依赖。"""

    settings: RestSettings
    clock: Clock
    client: httpx.AsyncClient | None
    sleep: Sleep

    def http(
        self,
        venue: str,
        groups: Sequence[str],
        *,
        min_burst: float = 0.0,
        slow_groups: Mapping[str, float] | None = None,
    ) -> HttpClient:
        """一个采集器一个 `HttpClient`；各分组各自一个令牌桶，速率取 `limit_for(venue)`。

        `slow_groups`：后台慢活的分组 → 它的速率占场所限速的比例（突发量同比例缩小）。
        """
        s, limit = self.settings, self.settings.limit_for(venue)
        source = f"{venue}.rest"
        client = self.client
        if client is None:
            client = build_async_client(
                proxy=s.http_proxy,
                timeout_s=s.http_timeout_s,
                max_connections=limit.max_concurrency,
                user_agent=s.http_user_agent,
            )
        burst = max(limit.burst, min_burst)
        limiters = {group: TokenBucket(limit.rps, burst, sleep=self.sleep) for group in groups}
        for group, share in (slow_groups or {}).items():
            capacity = max(1.0, burst * share)
            limiters[group] = TokenBucket(limit.rps * share, capacity, sleep=self.sleep)
        return HttpClient(
            client,
            source=source,
            policy=RetryPolicy.from_settings(s),
            limiters=limiters,
            max_concurrency=limit.max_concurrency,
            clock=self.clock,
            health=HealthTracker(
                source,
                fail_threshold=s.http_health_fail_threshold,
                stale_after_ms=s.health_stale_ms(),
            ),
            sleep=self.sleep,
        )


def _deps(
    settings: RestSettings, clock: Clock | None, client: httpx.AsyncClient | None, sleep: Sleep
) -> _Deps:
    return _Deps(settings, clock if clock is not None else SystemClock(), client, sleep)


def build_binance_rest(
    settings: RestSettings,
    *,
    clock: Clock | None = None,
    client: httpx.AsyncClient | None = None,
    sleep: Sleep = asyncio.sleep,
    options: CexRestOptions = DEFAULT_REST_OPTIONS,
) -> BinanceRestCollector:
    """币安现货 + U 本位。`client` 缺省时按配置新建（含代理），由采集器在 `aclose()` 时关闭。"""
    deps = _deps(settings, clock, client, sleep)
    # 桶容量至少要装得下最重的一次请求（现货订单簿），否则该请求的消耗会被截断到容量。
    heaviest = depth_weight(options.binance_depth_limit) / options.binance_spot_weight_per_token
    http = deps.http(
        "binance", (binance_rest.GROUP_SPOT, binance_rest.GROUP_FAPI), min_burst=heaviest
    )
    return BinanceRestCollector(http, deps.clock, options)


def build_binance_coinm_rest(
    settings: RestSettings,
    *,
    clock: Clock | None = None,
    client: httpx.AsyncClient | None = None,
    sleep: Sleep = asyncio.sleep,
    options: CexRestOptions = DEFAULT_REST_OPTIONS,
) -> BinanceCoinmRestCollector:
    """币安币本位（OI 与 1m K 线）。"""
    deps = _deps(settings, clock, client, sleep)
    http = deps.http("binance_coinm", (binance_coinm_rest.GROUP_DAPI,))
    return BinanceCoinmRestCollector(http, deps.clock, options)


def build_bybit_rest(
    settings: RestSettings,
    *,
    clock: Clock | None = None,
    client: httpx.AsyncClient | None = None,
    sleep: Sleep = asyncio.sleep,
    options: CexRestOptions = DEFAULT_REST_OPTIONS,
) -> BybitRestCollector:
    """Bybit 线性永续。"""
    deps = _deps(settings, clock, client, sleep)
    return BybitRestCollector(deps.http("bybit", (DEFAULT_GROUP,)), deps.clock, options)


def build_okx_rest(
    settings: RestSettings,
    *,
    clock: Clock | None = None,
    client: httpx.AsyncClient | None = None,
    sleep: Sleep = asyncio.sleep,
    options: CexRestOptions = DEFAULT_REST_OPTIONS,
) -> OkxRestCollector:
    """OKX USDT 本位永续。"""
    deps = _deps(settings, clock, client, sleep)
    return OkxRestCollector(deps.http("okx", (DEFAULT_GROUP,)), deps.clock, options)


def build_coinbase_rest(
    settings: RestSettings,
    *,
    clock: Clock | None = None,
    client: httpx.AsyncClient | None = None,
    sleep: Sleep = asyncio.sleep,
    options: CexRestOptions = DEFAULT_REST_OPTIONS,
) -> CoinbaseRestCollector:
    """Coinbase 现货。"""
    deps = _deps(settings, clock, client, sleep)
    slow = {coinbase_rest.GROUP_TRADES: options.coinbase_trades_rate_share}
    http = deps.http("coinbase", (DEFAULT_GROUP,), slow_groups=slow)
    return CoinbaseRestCollector(http, deps.clock, options)


def build_cex_rest_collectors(
    settings: RestSettings,
    *,
    clock: Clock | None = None,
    sleep: Sleep = asyncio.sleep,
    options: CexRestOptions = DEFAULT_REST_OPTIONS,
) -> tuple[RestBase, ...]:
    """五个 REST 采集器（币安、币安币本位、Bybit、OKX、Coinbase），各自独立的连接池与健康统计。"""
    return (
        build_binance_rest(settings, clock=clock, sleep=sleep, options=options),
        build_binance_coinm_rest(settings, clock=clock, sleep=sleep, options=options),
        build_bybit_rest(settings, clock=clock, sleep=sleep, options=options),
        build_okx_rest(settings, clock=clock, sleep=sleep, options=options),
        build_coinbase_rest(settings, clock=clock, sleep=sleep, options=options),
    )
