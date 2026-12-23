"""采集失败的公开说法：健康项与条目原因会下发到页面，原始报错只留在日志与异常里。"""

from __future__ import annotations

from typing import Final

from market.storage import StorageError
from netkit import (
    CollectorError,
    ExchangeApiError,
    HttpRequestError,
    HttpStatusError,
    RateLimitedError,
    ResponseFormatError,
)

__all__ = ["public_reason"]

_REASONS: Final[tuple[tuple[type[Exception], str], ...]] = (
    (TimeoutError, "请求超时"),
    (RateLimitedError, "被来源限流"),
    (HttpRequestError, "网络请求失败"),
    (ResponseFormatError, "返回内容与约定的格式不符"),
    (ExchangeApiError, "来源返回业务错误"),
    (CollectorError, "来源暂时不可用"),
    (StorageError, "写入本地库失败"),
)
"""异常类型 → 页面上能说的话；按顺序匹配，子类在前。"""
_UNEXPECTED: Final = "内部错误"


def public_reason(exc: Exception) -> str:
    """失败原因的公开说法。原始报错可能带网址、参数或响应片段，只进日志、不进页面。"""
    if isinstance(exc, HttpStatusError):
        return f"HTTP {exc.status}"
    return next((text for kind, text in _REASONS if isinstance(exc, kind)), _UNEXPECTED)
