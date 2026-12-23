"""各采集器共用的 HTTP 客户端：令牌桶限流、每主机并发上限、指数退避重试、健康统计。

只做 GET + JSON；不带任何鉴权头（全部是公开只读行情）。
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from common.clock import Clock
from common.logging import get_logger
from netkit.breaker import HostBlocks
from netkit.errors import (
    CollectorError,
    HttpRequestError,
    HttpStatusError,
    RateLimitedError,
    ResponseFormatError,
    RetryableResponseError,
)
from netkit.health import HealthTracker, SourceHealth
from netkit.policy import DEFAULT_SYMBOL_ERROR_STATUSES, HttpSettings, RetryPolicy
from netkit.ratelimit import TokenBucket
from netkit.renewing import RenewingClient

__all__ = [
    "DEFAULT_SYMBOL_ERROR_STATUSES",
    "HttpClient",
    "HttpSettings",
    "JsonCheck",
    "Params",
    "RetryPolicy",
    "build_async_client",
]

_log = get_logger(__name__)

Params = Mapping[str, str | int]
JsonCheck = Callable[[Any], None]
_FailureKind = Literal[
    "transport", "server", "rate_limit", "blocked", "denied", "client", "format", "check"
]

_RATE_LIMIT_STATUSES = frozenset({429, 418})
_SERVER_ERROR_MIN = 500
_CLIENT_ERROR_MIN = 400
_BODY_SNIPPET_CHARS = 200
_MS_PER_S = 1000


@dataclass(frozen=True, slots=True)
class _Success:
    body: Any
    latency_ms: int


@dataclass(frozen=True, slots=True)
class _Failure:
    kind: _FailureKind
    detail: str
    status: int | None = None
    retry_after_s: float | None = None
    body: str = ""

    @property
    def retryable(self) -> bool:
        return self.kind not in _NOT_RETRYABLE

    @property
    def affects_health(self) -> bool:
        return self.kind != "client"


# client：单标的 4xx；denied：与标的无关的 4xx（WAF、地区限制）；blocked：封禁期内没出网。
_NOT_RETRYABLE: frozenset[_FailureKind] = frozenset({"client", "denied", "blocked"})


class HttpClient:
    """带限流与重试的 JSON GET 客户端；一个采集器一个实例，对应一个健康数据源。"""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        source: str,
        policy: RetryPolicy,
        limiters: Mapping[str, TokenBucket],
        max_concurrency: int,
        clock: Clock,
        health: HealthTracker,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: Callable[[], float] = random.random,
        monotonic: Callable[[], float] = time.perf_counter,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError(f"max_concurrency 必须 ≥ 1: {max_concurrency}")
        self._client = client
        self._policy = policy
        self._limiters = dict(limiters)
        self._max_concurrency = max_concurrency
        self._clock = clock
        self._health = health
        self._sleep = sleep
        self._rng = rng
        self._monotonic = monotonic
        self._semaphores: dict[str, asyncio.Semaphore] = {}
        self._blocks = HostBlocks(clock)
        self._log = _log.bind(source=source)

    def health(self) -> SourceHealth:
        return self._health.snapshot(now_ms=self._clock.now_ms())

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get_json(
        self,
        url: str,
        params: Params | None = None,
        *,
        group: str,
        cost: float = 1.0,
        check: JsonCheck | None = None,
    ) -> Any:
        """GET 并解析 JSON。

        Args:
            url: 完整 URL（不含查询串）。
            params: 查询参数。
            group: 限流分组名，对应构造时传入的 `limiters`。
            cost: 本次请求消耗的令牌数（币安按端点权重，OKX 按请求数）。
            check: 可选的响应体检查；抛 `RetryableResponseError` 表示需要稍后重试。

        Raises:
            HttpStatusError: 不可重试的 4xx（单标的参数错误，或 401 / 403 / 451 等被拒）。
            RateLimitedError: 429 / 418 且无法在允许时间内恢复，或该主机仍在封禁期内（不出网）。
            HttpRequestError: 网络错误、超时、响应解码失败、5xx 重试耗尽。
            ResponseFormatError: 响应不是合法 JSON。
        """
        limiter = self._limiter(group)
        parsed = httpx.URL(url)
        semaphore = self._semaphore(parsed.host)
        waited_out_block = False
        for attempt in range(self._policy.max_retries + 1):
            await limiter.acquire(cost)
            async with semaphore:
                result = await self._guarded_attempt(
                    parsed.host, url, params, check, skip_block=waited_out_block
                )
            if isinstance(result, _Success):
                self._record_ok(result, parsed.path, attempt + 1, group)
                return result.body
            delay = self._retry_delay(result, attempt)
            if result.kind == "rate_limit":
                self._block_host(parsed.host, result, attempt, delay)
            if delay is None:
                raise self._give_up(result, parsed.path, attempt + 1, group)
            self._log.warning(
                "http_retry",
                path=parsed.path,
                attempt=attempt + 1,
                kind=result.kind,
                status=result.status,
                detail=result.detail,
                delay_s=round(delay, 3),
            )
            await self._sleep(delay)
            waited_out_block = result.kind == "rate_limit"
        raise AssertionError("unreachable: 重试循环必然以返回或抛出结束")  # pragma: no cover

    def _record_ok(self, result: _Success, path: str, attempts: int, group: str) -> None:
        self._health.record_ok(
            now_ms=self._clock.now_ms(), latency_ms=result.latency_ms, group=group
        )
        self._log.debug("http_ok", path=path, attempt=attempts, latency_ms=result.latency_ms)

    async def _guarded_attempt(
        self,
        host: str,
        url: str,
        params: Params | None,
        check: JsonCheck | None,
        *,
        skip_block: bool,
    ) -> _Success | _Failure:
        """出网前先看该主机是否在封禁期：短的原地等完，长的直接失败且不出网。

        `skip_block`：本请求刚按 Retry-After 等过，不再为同一个封禁期多等一次。
        """
        active = None if skip_block else self._blocks.active(host)
        if active is not None:
            block, remaining_s = active
            if remaining_s > self._policy.retry_after_max_s:
                return _Failure(
                    kind="blocked",
                    detail="主机仍在限流封禁期内，未发出请求",
                    status=block.status,
                    retry_after_s=remaining_s,
                )
            await self._sleep(remaining_s)
        return await self._attempt(url, params, check)

    def _block_host(self, host: str, failure: _Failure, attempt: int, delay: float | None) -> None:
        """429 / 418：登记主机封禁。时长取 Retry-After，没有就用本次（或下一次）的退避时长。"""
        seconds = failure.retry_after_s
        if seconds is None:
            seconds = delay if delay is not None else self._policy.backoff_s(attempt, rand=1.0)
        block = self._blocks.block(host, seconds=seconds, status=failure.status or 0)
        self._log.warning(
            "http_host_blocked",
            host=host,
            status=failure.status,
            block_s=round(seconds, 3),
            until_ms=block.until_ms,
        )

    def _limiter(self, group: str) -> TokenBucket:
        limiter = self._limiters.get(group)
        if limiter is None:
            raise ValueError(f"未知的限流分组: {group!r}（可用: {sorted(self._limiters)}）")
        return limiter

    def _semaphore(self, host: str) -> asyncio.Semaphore:
        semaphore = self._semaphores.get(host)
        if semaphore is None:
            semaphore = asyncio.Semaphore(self._max_concurrency)
            self._semaphores[host] = semaphore
        return semaphore

    async def _attempt(
        self, url: str, params: Params | None, check: JsonCheck | None
    ) -> _Success | _Failure:
        started = self._monotonic()
        try:
            response = await self._client.get(url, params=params)
        except httpx.HTTPError as exc:
            # 不只是 TransportError：响应体解码失败（DecodingError）、重定向过多等也在这里兜住，
            # 否则会绕过重试与健康统计，以非 CollectorError 的形式穿出去。
            return _Failure(kind="transport", detail=type(exc).__name__)
        latency_ms = int((self._monotonic() - started) * _MS_PER_S)
        failure = _classify_status(response, self._policy.symbol_error_statuses)
        if failure is not None:
            return failure
        try:
            body = response.json()
        except ValueError:
            return _Failure(kind="format", detail="响应不是合法 JSON", status=response.status_code)
        if check is not None:
            try:
                check(body)
            except RetryableResponseError as exc:
                return _Failure(kind="check", detail=str(exc), status=response.status_code)
        return _Success(body=body, latency_ms=latency_ms)

    def _retry_delay(self, failure: _Failure, attempt: int) -> float | None:
        """返回重试前要等的秒数；None 表示不再重试。"""
        if not failure.retryable or attempt >= self._policy.max_retries:
            return None
        if failure.retry_after_s is not None:
            if failure.retry_after_s > self._policy.retry_after_max_s:
                return None
            return failure.retry_after_s
        return self._policy.backoff_s(attempt, rand=self._rng())

    def _give_up(self, failure: _Failure, path: str, attempts: int, group: str) -> CollectorError:
        summary = _summarize(failure)
        if failure.affects_health:
            self._health.record_failure(summary, group=group)
        # 封禁期内被拦下的请求可能有上千个：封禁本身已在 http_host_blocked 里告警过，这里降级。
        emit = self._log.debug if failure.kind == "blocked" else self._log.error
        emit(
            "http_failed",
            path=path,
            attempts=attempts,
            kind=failure.kind,
            status=failure.status,
            detail=failure.detail,
            retry_after_s=failure.retry_after_s,
        )
        return _to_error(failure, path, attempts, summary)


def _classify_status(
    response: httpx.Response, symbol_error_statuses: frozenset[int]
) -> _Failure | None:
    status = response.status_code
    if status in _RATE_LIMIT_STATUSES:
        return _Failure(
            kind="rate_limit",
            detail="被限流" if status == httpx.codes.TOO_MANY_REQUESTS else "IP 被临时封禁",
            status=status,
            retry_after_s=_retry_after_s(response),
        )
    if status >= _SERVER_ERROR_MIN:
        return _Failure(kind="server", detail="服务端错误", status=status)
    if status >= _CLIENT_ERROR_MIN:
        snippet = response.text[:_BODY_SNIPPET_CHARS]
        kind: _FailureKind = "client" if status in symbol_error_statuses else "denied"
        return _Failure(kind=kind, detail="请求被拒绝", status=status, body=snippet)
    return None


def _retry_after_s(response: httpx.Response) -> float | None:
    """解析 Retry-After（秒数形式）；缺失或是 HTTP 日期形式时返回 None，走指数退避。"""
    raw = response.headers.get("Retry-After")
    if raw is None:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


def _summarize(failure: _Failure) -> str:
    prefix = f"HTTP {failure.status}" if failure.status is not None else "网络错误"
    return f"{prefix}: {failure.detail}"


def _to_error(failure: _Failure, path: str, attempts: int, summary: str) -> CollectorError:
    message = f"{path} {summary}（已尝试 {attempts} 次）"
    if failure.kind in ("client", "denied") and failure.status is not None:
        return HttpStatusError(
            f"{message} {failure.body}".rstrip(),
            path=path,
            status=failure.status,
            body=failure.body,
        )
    if failure.kind in ("rate_limit", "blocked") and failure.status is not None:
        return RateLimitedError(
            message,
            path=path,
            attempts=attempts,
            status=failure.status,
            retry_after_s=failure.retry_after_s,
        )
    if failure.kind == "format":
        return ResponseFormatError(message)
    return HttpRequestError(message, path=path, attempts=attempts)


def build_async_client(
    *, proxy: str | None, timeout_s: float, max_connections: int, user_agent: str
) -> httpx.AsyncClient:
    """创建 httpx 异步客户端；连接池名额漏光时会自己换新（见 `netkit.renewing`）。

    Args:
        proxy: 出站代理，支持 `http://` 与 `socks5://`；None 为直连。
        timeout_s: 连接 / 读 / 写 / 取连接各阶段的超时，秒。
        max_connections: 连接池上限（同时也是保活连接上限）。
        user_agent: `User-Agent` 头。
    """
    return RenewingClient(
        proxy=proxy,
        timeout=httpx.Timeout(timeout_s),
        limits=httpx.Limits(
            max_connections=max_connections, max_keepalive_connections=max_connections
        ),
        headers={"User-Agent": user_agent},
    )
