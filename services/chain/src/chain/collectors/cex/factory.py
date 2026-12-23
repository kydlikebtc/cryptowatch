"""组装 CEX 采集器与大额成交流：HTTP 客户端、限流、重试、健康、主机覆盖。

限流是**我方自限**，低于官方上限，并为同一出口 IP 上的其他服务留余量：

| 场所 | 官方上限（2026-12-23 核对） | 自限 |
|---|---|---|
| 币安 `/futures/data/*` | 1000 次 / 5 分钟 / IP | 0.6 次 / 秒、桶 15：任意 5 分钟 ≤ 195，不到两成 |
| Bybit | 600 次 / 5 秒 / IP | 5 次 / 秒 |
| OKX 统计接口 | 5 次 / 2 秒（IP + 合约，持仓量为 10 次） | 1.5 次 / 秒，全部统计接口共用 |
| OKX 公共接口 | 10–20 次 / 2 秒（强平单接口查不到） | 2 次 / 秒 |
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

import httpx

from chain.collectors.cex import binance, okx_api
from chain.collectors.cex.big_agg import BigAggConfig
from chain.collectors.cex.big_codecs import (
    BINANCE_FAPI_WS_URL,
    BYBIT_WS_URL,
    OKX_WS_URL,
    BigCodec,
    BinanceBigCodec,
    BybitBigCodec,
    OkxBigCodec,
)
from chain.collectors.cex.big_stream import CexBigTradeStream
from chain.collectors.cex.binance import BINANCE_FAPI_URL, BinanceRest
from chain.collectors.cex.bybit import BYBIT_URL, BybitRest
from chain.collectors.cex.okx import OkxRest
from chain.collectors.cex.okx_api import OKX_URL, ContractSizes, OkxApi
from chain.collectors.cex.rest_base import CexRestBase, RestDeps
from chain.collectors.cex.ws_transport import WsConfig, WsConnect, websockets_connect
from chain.collectors.http_client import build_async_client
from chain.config import Settings
from chain.domain import CEX_REST_SOURCES, CexVenue
from chain.rules import CexRules
from chain.rules.panorama import BigRules
from common.clock import Clock
from netkit import DEFAULT_GROUP, HealthTracker, HttpClient, RetryPolicy, TokenBucket

__all__ = ["OKX_WS_AUX_SOURCE", "QUOTE", "Wiring", "build_big_stream", "build_rest"]

QUOTE: Final = "USDT"
OKX_WS_AUX_SOURCE: Final = "okx.big.instruments"
_MAX_CONCURRENCY: Final = 2

Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class _Bucket:
    """一个令牌桶及共用它的健康分组。分组各自统计失败，一组成功不会掩盖另一组整组不可用。"""

    rate_per_s: float
    burst: float
    groups: tuple[str, ...]


_BUCKETS: Final[Mapping[CexVenue, tuple[_Bucket, ...]]] = MappingProxyType(
    {
        "binance": (
            _Bucket(0.6, 15, (binance.GROUP_OI, binance.GROUP_TOP_RATIO, binance.GROUP_ALL_RATIO)),
        ),
        "bybit": (_Bucket(5, 5, (DEFAULT_GROUP,)),),
        "okx": (_Bucket(1.5, 1, (okx_api.GROUP_RUBIK,)), _Bucket(2, 2, (okx_api.GROUP_PUBLIC,))),
    }
)


@dataclass(frozen=True, slots=True)
class Wiring:
    """可注入的外部依赖；默认值即生产用法。

    Attributes:
        client: 缺省按配置新建（含代理），由采集器在 `aclose()` 时关闭。
        connect: WS 传输；缺省用真实的 `websockets`。
    """

    settings: Settings
    clock: Clock
    client: httpx.AsyncClient | None = None
    connect: WsConnect | None = None
    sleep: Sleep = asyncio.sleep

    def http(self, venue: CexVenue, source: str) -> HttpClient:
        """一个数据源一个 `HttpClient`：独立的连接池、重试与健康统计。"""
        s = self.settings
        client = self.client or build_async_client(
            proxy=s.http_proxy,
            timeout_s=s.http_timeout_s,
            max_connections=_MAX_CONCURRENCY,
            user_agent=s.http_user_agent,
        )
        limiters = {
            group: bucket
            for spec in _BUCKETS[venue]
            for bucket in (TokenBucket(spec.rate_per_s, spec.burst, sleep=self.sleep),)
            for group in spec.groups
        }
        return HttpClient(
            client,
            source=source,
            policy=RetryPolicy.from_settings(s),
            limiters=limiters,
            max_concurrency=_MAX_CONCURRENCY,
            clock=self.clock,
            health=HealthTracker(
                source,
                fail_threshold=s.http_health_fail_threshold,
                stale_after_ms=s.health_stale_ms(s.cex_interval_s),
            ),
            sleep=self.sleep,
        )


_REST: Final[Mapping[CexVenue, type[CexRestBase]]] = MappingProxyType(
    {"binance": BinanceRest, "bybit": BybitRest, "okx": OkxRest}
)


def build_rest(venue: CexVenue, wiring: Wiring, rules: CexRules) -> CexRestBase:
    """一所的 REST 采集器。"""
    s = wiring.settings
    hosts: Mapping[CexVenue, str] = {
        "binance": s.binance_fapi_base_url or BINANCE_FAPI_URL,
        "bybit": s.bybit_base_url or BYBIT_URL,
        "okx": s.okx_base_url or OKX_URL,
    }
    deps = RestDeps(
        http=wiring.http(venue, CEX_REST_SOURCES[venue]),
        clock=wiring.clock,
        base_url=hosts[venue],
        quote=QUOTE,
        oi_side_factor=rules.oi_side_factor[venue],
    )
    return _REST[venue](deps)


def build_big_stream(venue: CexVenue, wiring: Wiring, rules: BigRules) -> CexBigTradeStream:
    """一所的大额成交流。"""
    config = WsConfig.from_settings(wiring.settings, app_heartbeat=venue != "binance")
    codec, on_close = _codec(venue, wiring)
    return CexBigTradeStream(
        codec,
        agg=BigAggConfig(tiers_usd=rules.tiers_usd, bin_usd=rules.store_bin_usd),
        connect=wiring.connect or websockets_connect(config),
        config=config,
        clock=wiring.clock,
        on_close=on_close,
    )


def _codec(
    venue: CexVenue, wiring: Wiring
) -> tuple[BigCodec, Callable[[], Awaitable[None]] | None]:
    s = wiring.settings
    if venue == "binance":
        return BinanceBigCodec(s.binance_fapi_ws_url or BINANCE_FAPI_WS_URL, QUOTE), None
    if venue == "bybit":
        return BybitBigCodec(s.bybit_ws_url or BYBIT_WS_URL, QUOTE), None
    http = wiring.http("okx", OKX_WS_AUX_SOURCE)
    sizes = ContractSizes(OkxApi(http, s.okx_base_url or OKX_URL), QUOTE)
    return OkxBigCodec(sizes.refresh, s.okx_ws_url or OKX_WS_URL, QUOTE), http.aclose
