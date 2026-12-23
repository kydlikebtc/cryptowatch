"""重试策略与它需要的配置字段。"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Protocol

__all__ = ["DEFAULT_SYMBOL_ERROR_STATUSES", "HttpSettings", "RetryPolicy"]

# 只跟「这一个标的 / 这一组参数」有关的 4xx：不重试，也不代表数据源不可用。
DEFAULT_SYMBOL_ERROR_STATUSES: frozenset[int] = frozenset({400, 404})


class HttpSettings(Protocol):
    """`RetryPolicy.from_settings` 需要的配置字段（结构化匹配，各服务的配置类照此命名即可）。"""

    @property
    def http_max_retries(self) -> int: ...
    @property
    def http_backoff_base_s(self) -> float: ...
    @property
    def http_backoff_max_s(self) -> float: ...
    @property
    def http_retry_after_max_s(self) -> float: ...
    @property
    def http_backoff_jitter(self) -> float: ...
    @property
    def http_symbol_error_statuses(self) -> Collection[int]: ...


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """重试策略。`max_retries` 是首次请求之外的重试次数。"""

    max_retries: int
    backoff_base_s: float
    backoff_max_s: float
    retry_after_max_s: float
    jitter_ratio: float
    symbol_error_statuses: frozenset[int] = DEFAULT_SYMBOL_ERROR_STATUSES
    """不计入健康失败的 4xx（单标的参数错误）；其余 4xx（401 / 403 / 451 等）视为数据源被拒。"""

    @classmethod
    def from_settings(cls, settings: HttpSettings) -> RetryPolicy:
        return cls(
            max_retries=settings.http_max_retries,
            backoff_base_s=settings.http_backoff_base_s,
            backoff_max_s=settings.http_backoff_max_s,
            retry_after_max_s=settings.http_retry_after_max_s,
            jitter_ratio=settings.http_backoff_jitter,
            symbol_error_statuses=frozenset(settings.http_symbol_error_statuses),
        )

    def backoff_s(self, attempt: int, *, rand: float) -> float:
        """第 `attempt` 次（从 0 起）失败后的退避秒数：指数增长、封顶、再加抖动。"""
        capped: float = min(self.backoff_max_s, self.backoff_base_s * 2**attempt)
        return capped * (1.0 + self.jitter_ratio * rand)
