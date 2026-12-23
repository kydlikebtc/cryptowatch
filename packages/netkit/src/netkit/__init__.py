"""共享网络组件：带限流 / 重试 / 主机熔断 / 健康统计的 JSON GET 客户端。

squeeze 与 market 两个服务共用（服务之间不许互相 import，通用实现都放这里）。用法::

    from netkit import HealthTracker, HttpClient, RetryPolicy, TokenBucket, build_async_client

    http = HttpClient(
        build_async_client(proxy=None, timeout_s=10, max_connections=8, user_agent="m/0.1"),
        source="bybit.rest",
        policy=RetryPolicy.from_settings(settings),      # 或直接构造 RetryPolicy(...)
        limiters={"public": TokenBucket(rate_per_s=5, capacity=10)},
        max_concurrency=4,
        clock=SystemClock(),
        health=HealthTracker("bybit.rest", fail_threshold=3, stale_after_ms=90_000),
    )
    body = await http.get_json(url, {"category": "linear"}, group="public")
    http.health()  # -> SourceHealth

- `get_json` 的 `group` 必须是构造时 `limiters` 里的键；`cost` 是本次请求消耗的令牌数。
- 429 / 418 会登记主机级封禁：封禁期内同主机的请求不出网
  （短的原地等，长的直接抛 `RateLimitedError`）。
- 所有可预期失败都是 `CollectorError` 的子类；`HttpStatusError`（单标的 4xx）不计入健康失败。
"""

from netkit.breaker import HostBlock, HostBlocks
from netkit.errors import (
    CollectorError,
    ExchangeApiError,
    HttpRequestError,
    HttpStatusError,
    RateLimitedError,
    ResponseFormatError,
    RetryableResponseError,
)
from netkit.health import DEFAULT_GROUP, GroupState, HealthState, HealthTracker, SourceHealth
from netkit.http import (
    DEFAULT_SYMBOL_ERROR_STATUSES,
    HttpClient,
    HttpSettings,
    JsonCheck,
    Params,
    RetryPolicy,
    build_async_client,
)
from netkit.ratelimit import TokenBucket
from netkit.redact import describe_error, redact_userinfo
from netkit.renewing import RenewingClient

__all__ = [
    "DEFAULT_GROUP",
    "DEFAULT_SYMBOL_ERROR_STATUSES",
    "CollectorError",
    "ExchangeApiError",
    "GroupState",
    "HealthState",
    "HealthTracker",
    "HostBlock",
    "HostBlocks",
    "HttpClient",
    "HttpRequestError",
    "HttpSettings",
    "HttpStatusError",
    "JsonCheck",
    "Params",
    "RateLimitedError",
    "RenewingClient",
    "ResponseFormatError",
    "RetryPolicy",
    "RetryableResponseError",
    "SourceHealth",
    "TokenBucket",
    "build_async_client",
    "describe_error",
    "redact_userinfo",
]
