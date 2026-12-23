"""采集器异常层次。

约定：消息里只放路径（不含查询串）、状态码与交易所返回的简短说明，便于直接写进日志与块里的错误列表。
"""

from __future__ import annotations

__all__ = [
    "CollectorError",
    "ExchangeApiError",
    "HttpRequestError",
    "HttpStatusError",
    "RateLimitedError",
    "ResponseFormatError",
    "RetryableResponseError",
]


class CollectorError(Exception):
    """采集器所有可预期错误的基类。"""


class HttpRequestError(CollectorError):
    """重试耗尽后仍失败的请求（网络错误、超时、5xx、业务层要求重试）。"""

    def __init__(self, message: str, *, path: str, attempts: int) -> None:
        super().__init__(message)
        self.path = path
        self.attempts = attempts


class RateLimitedError(HttpRequestError):
    """被限流（429）或被封禁（418），且无法在允许的等待时间内恢复。"""

    def __init__(
        self, message: str, *, path: str, attempts: int, status: int, retry_after_s: float | None
    ) -> None:
        super().__init__(message, path=path, attempts=attempts)
        self.status = status
        self.retry_after_s = retry_after_s


class HttpStatusError(CollectorError):
    """不可重试的 4xx（参数错误、合约不存在等）。"""

    def __init__(self, message: str, *, path: str, status: int, body: str) -> None:
        super().__init__(message)
        self.path = path
        self.status = status
        self.body = body


class ResponseFormatError(CollectorError):
    """响应不是合法 JSON，或结构与官方文档不符。"""


class RetryableResponseError(CollectorError):
    """由响应体检查回调抛出：HTTP 200 但业务层要求稍后重试（如 OKX 的 50011）。"""


class ExchangeApiError(CollectorError):
    """交易所业务错误（HTTP 成功但返回错误码）。"""

    def __init__(self, message: str, *, path: str, code: str) -> None:
        super().__init__(message)
        self.path = path
        self.code = code
