"""宏观来源的 HTTP 组装：限流、重试、代理、健康统计沿用 `netkit.HttpClient`。

`netkit.HttpClient` 只认 JSON；官方日程页是 HTML，这里用 `TextClient` 把非 JSON 的 200 响应包成
一个 JSON 字符串，`get_json` 于是直接返回页面文字，不必另写一套限流与重试。

`netkit` 把断网、读超时、5xx 都报成同一种 `HttpRequestError`。这里要把「根本没连上」单独认出来
（`NotConnectedError`）：没送出去的请求不占对方的额度，可以早点再试（见 `gate.py`）。
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any, Final

import httpx

from common.clock import Clock
from market.collectors.cex.factory_rest import RestSettings
from netkit import (
    DEFAULT_GROUP,
    HealthTracker,
    HttpClient,
    HttpRequestError,
    Params,
    RateLimitedError,
    RenewingClient,
    RetryPolicy,
    TokenBucket,
)

__all__ = [
    "GROUP",
    "MacroHttp",
    "MacroHttpClient",
    "NotConnectedError",
    "Sleep",
    "TextClient",
    "build_macro_http",
    "contact_user_agent",
]

Sleep = Callable[[float], Awaitable[None]]
GROUP: Final = DEFAULT_GROUP

_PLACEHOLDER_PREFIX: Final = "CHANGE_ME"
_CONTACT_RE: Final = re.compile(r"[\x21-\x7e]+(?:@|://)[\x21-\x7e]+")
_NOT_CONNECTED: Final = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
    httpx.ProxyError,
)
"""一定没把请求送到对方的几种报错：解析 / 握手失败、连不上、没等到空闲连接、代理没接通。"""


class NotConnectedError(HttpRequestError):
    """每次尝试都停在建立连接这一步：请求没有送出去，不占对方的额度。"""


class TextClient(RenewingClient):
    """`get()` 遇到非 JSON 的 200 响应时，把正文包成 JSON 字符串；其余响应原样返回。

    `sent` 数有几个请求可能送到了对方那里：只有明确没连上的不算，读超时、被取消这类说不清的都算。
    """

    sent: int = 0

    async def get(
        self, url: httpx.URL | str, *, params: Any = None, **kwargs: Any
    ) -> httpx.Response:
        try:
            response = await super().get(url, params=params, **kwargs)
        except _NOT_CONNECTED:
            raise
        except BaseException:
            self.sent += 1
            raise
        self.sent += 1
        is_json = "json" in response.headers.get("Content-Type", "").casefold()
        if response.status_code != httpx.codes.OK or is_json:
            return response
        return httpx.Response(
            response.status_code,
            headers={"Content-Type": "application/json"},
            content=json.dumps(response.text).encode(),
            request=response.request,
        )


class MacroHttpClient(HttpClient):
    """与 `HttpClient` 相同，只多认一种失败：每次尝试都没连上时抛 `NotConnectedError`。"""

    def __init__(self, client: TextClient, **options: Any) -> None:
        super().__init__(client, **options)
        self._text = client

    async def get_json(self, url: str, params: Params | None = None, **options: Any) -> Any:
        """见 `HttpClient.get_json`。

        Raises:
            NotConnectedError: 重试用完，而且没有一次把请求送出去。
        """
        before = self._text.sent
        try:
            return await super().get_json(url, params, **options)
        except RateLimitedError:  # 封禁期内也没出网，但那是对方要求的，不能当没连上
            raise
        except HttpRequestError as exc:
            if self._text.sent != before:
                raise
            raise NotConnectedError(str(exc), path=exc.path, attempts=exc.attempts) from exc


@dataclass(frozen=True, slots=True)
class MacroHttp:
    """各来源组装 HTTP 客户端共用的依赖。"""

    settings: RestSettings
    clock: Clock
    sleep: Sleep = asyncio.sleep


def contact_user_agent(user_agent: str, contact: str) -> str:
    """给要求自报联系方式的官方源用的 User-Agent：`<应用名/版本> (<联系方式>)`。

    Raises:
        ValueError: 联系方式为空、是模板占位值，或不是可打印 ASCII 的邮箱 / 网址
            （报错信息不带取值）。
    """
    value = contact.strip()
    if value.upper().startswith(_PLACEHOLDER_PREFIX) or not _CONTACT_RE.fullmatch(value):
        raise ValueError("MARKET_HTTP_CONTACT 必须是真实可用的邮箱或网址（可打印 ASCII，不含空白）")
    return f"{user_agent} ({value})"


def build_macro_http(
    deps: MacroHttp,
    venue: str,
    *,
    source: str,
    cycle_s: int,
    user_agent: str | None = None,
) -> HttpClient:
    """组装一个宏观来源的 `HttpClient`。

    Args:
        venue: 限流配置名（`settings.limit_for(venue)`；没配的用最保守的兜底值）。
        source: 健康数据源名，如 "bitview.rest"。
        cycle_s: 采集周期，秒；健康「过旧」按它的倍数判断。
        user_agent: 覆盖默认的 User-Agent（只有要求自报联系方式的来源才给）。
    """
    s, limit = deps.settings, deps.settings.limit_for(venue)
    client = TextClient(
        proxy=s.http_proxy,
        timeout=httpx.Timeout(s.http_timeout_s),
        limits=httpx.Limits(
            max_connections=limit.max_concurrency, max_keepalive_connections=limit.max_concurrency
        ),
        headers={"User-Agent": user_agent if user_agent is not None else s.http_user_agent},
    )
    return MacroHttpClient(
        client,
        source=source,
        # 这些来源没有「单个标的不存在」这种 4xx：404 就是路径或序列改名，要算数据源失败。
        policy=replace(RetryPolicy.from_settings(s), symbol_error_statuses=frozenset()),
        limiters={GROUP: TokenBucket(limit.rps, limit.burst, sleep=deps.sleep)},
        max_concurrency=limit.max_concurrency,
        clock=deps.clock,
        health=HealthTracker(
            source,
            fail_threshold=s.http_health_fail_threshold,
            stale_after_ms=s.health_stale_ms(cycle_s),
        ),
        sleep=deps.sleep,
    )
