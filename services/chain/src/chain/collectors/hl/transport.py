"""info 接口的 HTTP 组装：在不改 `netkit.HttpClient` 的前提下，让每一次出网都先过权重预算。

`HttpClient` 本身只做 GET、限流用自带的令牌桶。这里用三个小适配复用它的重试、主机熔断与健康统计：

- `PostJsonClient`：把它发出的 `get(url, params=...)` 改成 POST + JSON 请求体；响应是 429 / 418 时
  立刻回调，让**全体**请求停下来，而不是等这个请求自己重试完；
- `BudgetGate`：把「取令牌」转给 `HlBudget.acquire`。`HttpClient` 每次尝试（含重试）前都取一次，
  所以重试也记账、也会被 429 之后的暂停挡住；
- `InfoHealth`：各类别共用一个失败计数，另记「请求成功但解析不了」的接口。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any, Final

import httpx

from chain.collectors.http_client import RenewingClient
from chain.config import Settings
from chain.domain import BUDGET_CATEGORIES, SRC_HL_INFO, SourceHealth
from chain.ports import HlBudget
from common.clock import Clock
from netkit import DEFAULT_GROUP, HealthTracker, HttpClient, RetryPolicy, TokenBucket

__all__ = ["BudgetGate", "InfoHealth", "PostJsonClient", "build_info_http"]

_RATE_LIMIT_STATUSES: Final = frozenset({429, 418})


class PostJsonClient(RenewingClient):
    """`get()` 实际发 POST；被限流时先通知预算，再把响应交还给 `HttpClient` 走重试。"""

    def __init__(self, *, on_rate_limited: Callable[[], None], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._on_rate_limited = on_rate_limited

    async def get(
        self, url: httpx.URL | str, *, params: Any = None, **kwargs: Any
    ) -> httpx.Response:
        """查询参数改作 JSON 请求体。"""
        response = await self.post(url, json=dict(params or {}), **kwargs)
        if response.status_code in _RATE_LIMIT_STATUSES:
            self._on_rate_limited()
        return response


class BudgetGate(TokenBucket):
    """一个类别的闸门：接口与 `TokenBucket` 相同，额度由共用的 `HlBudget` 决定。"""

    def __init__(self, budget: HlBudget, category: str) -> None:
        super().__init__(rate_per_s=1.0, capacity=1.0)  # 基类自己的桶不使用
        self._budget = budget
        self._category = category

    async def acquire(self, cost: float = 1.0) -> float:
        """排队拿 `cost` 点权重；等待时长由预算自己记日志，这里恒返回 0。"""
        await self._budget.acquire(int(cost), self._category)
        return 0.0


class InfoHealth(HealthTracker):
    """info 接口的健康：请求失败按整个源计数，解析失败按接口计数。

    - 请求失败不按类别分组：所有类别打的是同一个地址，而有的类别很久才用一次，分组的话它上次失败的
      记录会一直把整个源标红。
    - 解析失败要按接口分开：账户状态天天成功，会把「成交明细换了格式」盖住。
    """

    def __init__(self, *, fail_threshold: int, stale_after_ms: int) -> None:
        super().__init__(SRC_HL_INFO, fail_threshold=fail_threshold, stale_after_ms=stale_after_ms)
        self._threshold = fail_threshold
        self._broken: dict[str, tuple[int, str]] = {}

    def record_ok(self, *, now_ms: int, latency_ms: int, group: str = DEFAULT_GROUP) -> None:
        """一次成功的请求；`group` 是权重类别，不用来分组。"""
        super().record_ok(now_ms=now_ms, latency_ms=latency_ms)

    def record_failure(self, error: str, *, group: str = DEFAULT_GROUP) -> None:
        """一次最终失败的请求。"""
        super().record_failure(error)

    def endpoint_ok(self, endpoint: str) -> None:
        """这个接口的响应解析成功。"""
        self._broken = {name: v for name, v in self._broken.items() if name != endpoint}

    def endpoint_broken(self, endpoint: str, error: str) -> None:
        """这个接口拒绝了请求体，或响应结构对不上：多半是接口变了。"""
        count = self._broken.get(endpoint, (0, ""))[0] + 1
        self._broken = {**self._broken, endpoint: (count, error)}

    def snapshot(self, *, now_ms: int | None = None) -> SourceHealth:
        """请求层正常、但某个接口连续解析失败达到阈值，也算不可用。"""
        base = super().snapshot(now_ms=now_ms)
        failing = [(n, name, err) for name, (n, err) in self._broken.items()]
        if not base.ok or not failing or max(failing)[0] < self._threshold:
            return base
        _, name, error = max(failing)
        return replace(base, ok=False, error=f"{name}: {error}")


def build_info_http(
    settings: Settings,
    budget: HlBudget,
    clock: Clock,
    health: InfoHealth,
    *,
    max_connections: int,
) -> HttpClient:
    """组装 info 接口用的 `HttpClient`；限流分组名就是权重类别。"""
    client = PostJsonClient(
        on_rate_limited=budget.note_rate_limited,
        proxy=settings.http_proxy,
        timeout=httpx.Timeout(settings.http_timeout_s),
        limits=httpx.Limits(
            max_connections=max_connections, max_keepalive_connections=max_connections
        ),
        headers={"User-Agent": settings.http_user_agent},
    )
    return HttpClient(
        client,
        source=SRC_HL_INFO,
        policy=RetryPolicy.from_settings(settings),
        limiters={category: BudgetGate(budget, category) for category in BUDGET_CATEGORIES},
        max_concurrency=max_connections,
        clock=clock,
        health=health,
    )
