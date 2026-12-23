"""采集器共用的网络层：限速、临时故障重试、封禁即停。

在 `netkit.HttpClient` 之上改一条规矩：收到限流 / 封禁类状态码（429、418、403、451 等，或各所
自己的限流业务码）后**整个来源停用**，之后的请求不再出网——回补是一次性的大批量请求，和线上服务
共用出口 IP，撞着封禁硬重试只会把线上也拖下水。网络错误与 5xx 属于临时故障，按指数退避重试。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final

import httpx

from common.clock import SystemClock
from common.logging import get_logger
from netkit import (
    HealthTracker,
    HttpClient,
    HttpRequestError,
    HttpStatusError,
    JsonCheck,
    Params,
    RateLimitedError,
    RenewingClient,
    ResponseFormatError,
    RetryPolicy,
    TokenBucket,
    build_async_client,
)
from research.errors import BackfillError

__all__ = ["UNDOCUMENTED_RPS", "HistoryHttp", "PostJsonClient", "SourceBlockedError", "bucket"]

_log = get_logger(__name__)

UNDOCUMENTED_RPS: Final = 2.0
"""官方没有公布限额的来源一律按每秒 2 次跑（规格 2.4），不再乘占比。"""
_BLOCKED_STATUSES: Final = frozenset({401, 403, 451})
_MAX_ATTEMPTS: Final = 5
_BACKOFF_BASE_S: Final = 1.0
_TIMEOUT_S: Final = 30.0
_USER_AGENT: Final = "research-backfill/0.1"

# 重试由本模块做：netkit 自带的重试会在 429 之后按 Retry-After 等完再发。
_NO_RETRY: Final = RetryPolicy(
    max_retries=0, backoff_base_s=0.0, backoff_max_s=0.0, retry_after_max_s=0.0, jitter_ratio=0.0
)

Sleep = Callable[[float], Awaitable[None]]


class SourceBlockedError(BackfillError):
    """来源限流或封禁了我们：本次运行内不再访问它。"""


class PostJsonClient(RenewingClient):
    """`get()` 实际发 POST、查询参数改作 JSON 请求体（只读查询型的 POST 接口用）。"""

    async def get(
        self, url: httpx.URL | str, *, params: Any = None, **kwargs: Any
    ) -> httpx.Response:
        return await self.post(url, json=dict(params or {}), **kwargs)


def bucket(limit_per_s: float, share: float, *, max_cost: float = 1.0) -> TokenBucket:
    """按「官方限额 × 占比」建令牌桶；容量只够一次请求，没有突发。"""
    return TokenBucket(limit_per_s * share, max_cost)


def _client(proxy: str | None, *, post_json: bool) -> httpx.AsyncClient:
    if not post_json:
        return build_async_client(
            proxy=proxy, timeout_s=_TIMEOUT_S, max_connections=1, user_agent=_USER_AGENT
        )
    return PostJsonClient(
        proxy=proxy, timeout=httpx.Timeout(_TIMEOUT_S), headers={"User-Agent": _USER_AGENT}
    )


class HistoryHttp:
    """一个来源的只读 JSON 客户端；请求逐个发出，不并发。"""

    def __init__(
        self,
        source: str,
        *,
        limiters: Mapping[str, TokenBucket],
        proxy: str | None = None,
        post_json: bool = False,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._source = source
        self._sleep = sleep
        self._blocked: str | None = None
        self._http = HttpClient(
            _client(proxy, post_json=post_json),
            source=f"{source}.history",
            policy=_NO_RETRY,
            limiters=limiters,
            max_concurrency=1,
            clock=SystemClock(),
            health=HealthTracker(source, fail_threshold=1, stale_after_ms=1),
        )

    async def get(
        self,
        url: str,
        params: Params | None = None,
        *,
        group: str,
        cost: float = 1.0,
        check: JsonCheck | None = None,
    ) -> Any:
        """取一次 JSON。

        Args:
            group / cost: 限速分组与本次消耗的额度。
            check: 响应体检查；抛 `netkit.RetryableResponseError` 表示临时故障、
                `SourceBlockedError` 表示被限流、其余 `BackfillError` 表示不可恢复。

        Raises:
            SourceBlockedError: 被限流 / 封禁，或本次运行内早先已被限流（不出网）。
            BackfillError: 其余 4xx、业务错误，或临时故障重试用尽。
        """
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            if self._blocked is not None:
                raise SourceBlockedError(self._blocked)
            try:
                return await self._http.get_json(url, params, group=group, cost=cost, check=check)
            except (SourceBlockedError, RateLimitedError, HttpStatusError) as exc:
                raise self._refused(exc) from exc
            except (HttpRequestError, ResponseFormatError) as exc:
                if attempt == _MAX_ATTEMPTS:
                    raise BackfillError(f"{self._source}: 重试用尽: {exc}") from exc
                delay_s = _BACKOFF_BASE_S * 2 ** (attempt - 1)
                _log.warning("history_retry", source=self._source, attempt=attempt,
                             delay_s=delay_s, detail=str(exc))  # fmt: skip
                await self._sleep(delay_s)
        raise AssertionError("unreachable: 循环必然以返回或抛出结束")  # pragma: no cover

    def _refused(self, exc: Exception) -> BackfillError:
        if isinstance(exc, HttpStatusError) and exc.status not in _BLOCKED_STATUSES:
            return BackfillError(f"{self._source}: {exc}")
        self._blocked = f"{self._source}: 被限流或封禁，本次运行内停用该来源: {exc}"
        _log.error("history_source_blocked", source=self._source, detail=str(exc))
        return SourceBlockedError(self._blocked)

    async def aclose(self) -> None:
        """关闭连接。"""
        await self._http.aclose()
