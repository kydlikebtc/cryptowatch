"""推送渠道共用的 HTTP 小工具：发 JSON、把失败折成结果、以及**不让密钥进日志**的两道防线。

令牌与 webhook 地址本身就是密钥，而三家的接口都把它放在 URL 里（Telegram 在路径、企业微信在
查询串、飞书在路径）。所以：

1. 本包自己的日志与 `SendResult.error` 从不带 URL，也不带异常的消息文本（`httpx` 的异常消息
   可能含地址），只带异常类型名、HTTP 状态码与渠道返回的错误码 / 说明，并再过一遍 `redact`。
2. `httpx` 自己会在 INFO 级别把完整请求 URL 打进名为 `httpx` 的日志器。`guard_logs` 在那个
   日志器上挂一个过滤器，把出现的密钥替换成 `***`；渠道创建时挂上、关闭时摘掉。
   底层的 `httpcore` 在 DEBUG 级别的跟踪日志目前不带请求路径（已核对它的 `Request` 打印形式），
   但过滤器同样挂在它的几个日志器上，免得哪次升级后带上了。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

import httpx

from netkit import RenewingClient
from sentinelkit.notify.settings import HttpClientSettings
from sentinelkit.notify.types import SendResult

__all__ = [
    "MASK",
    "HttpReply",
    "build_client",
    "guard_logs",
    "http_retryable",
    "http_uncertain",
    "no_response",
    "post_json",
    "redact",
    "secret_parts",
]

MASK: Final = "***"
_GUARDED_LOGGERS: Final = (
    "httpx",
    "httpcore.connection",
    "httpcore.http11",
    "httpcore.http2",
    "httpcore.proxy",
    "httpcore.socks",
)
"""过滤器不沿日志器层级继承，所以每个会打请求信息的日志器都要单独挂。"""
_MIN_SECRET_CHARS: Final = 6
_RETRYABLE_STATUS: Final = frozenset({408, 425, 429})
_SERVER_ERROR_MIN: Final = 500
_GATEWAY_TIMEOUT: Final = 504
_CONNECT_SHARE: Final = 0.5
"""连接阶段（含等连接池名额）最多占单次请求时限的比例：连不上要先于总时限报出来，才分得清
「没发出去」，也才轮得到客户端换连接池。"""
_NEVER_SENT: Final = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
    httpx.ProxyError,
    httpx.UnsupportedProtocol,
    httpx.LocalProtocolError,
    httpx.InvalidURL,
)
"""这些异常出在连上对方之前（按 httpx 文档的异常层级核对）：请求没有发出去，重发是安全的。
其余的（读 / 写超时、读写中断、对方协议错误、总时限到点）都可能发生在请求送达之后。"""


@dataclass(frozen=True, slots=True)
class HttpReply:
    """一次 POST 的结果。

    Attributes:
        status: HTTP 状态码；没拿到响应为 None。
        body: 响应体解析出的 JSON 对象；不是 JSON 对象为 None。
        failure: 没拿到响应的原因（异常类型名，如 "ConnectTimeout"）；拿到响应为 None。
        retry_after_s: 响应头 `Retry-After` 给的等待秒数（只认秒数写法）；没有为 None。
        uncertain: 没拿到响应、而请求可能已经发到对方（读超时、连接中途断开、总时限到点）
            为 True；还没连上就失败（请求肯定没发出去）为 False。
    """

    status: int | None
    body: Mapping[str, Any] | None
    failure: str | None = None
    retry_after_s: float | None = None
    uncertain: bool = False


def redact(text: str, secrets: Sequence[str]) -> str:
    """把 `text` 里出现的每个密钥替换成 `***`（先替换长的，避免短的把长的切碎）。"""
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        text = text.replace(secret, MASK)
    return text


def secret_parts(url: str) -> tuple[str, ...]:
    """一个 webhook 地址里需要遮蔽的片段：完整地址、路径末段、各查询参数的值。

    `httpx` 打日志时会把地址规范化，整串未必原样出现，所以把承载密钥的片段单独列出来。
    太短的片段（少于 6 个字符）不列，免得把日志里无关的词也遮掉。
    """
    try:
        parsed = httpx.URL(url)
    except httpx.InvalidURL:
        return (url,)
    last_segment = parsed.path.rstrip("/").rsplit("/", 1)[-1]
    pieces = (last_segment, *(value for _, value in parsed.params.multi_items()))
    return (url, *(piece for piece in pieces if len(piece) >= _MIN_SECRET_CHARS))


class _SecretFilter(logging.Filter):
    """把日志记录里出现的密钥替换成 `***`；不丢弃任何记录。"""

    def __init__(self, secrets: Sequence[str]) -> None:
        super().__init__()
        self._secrets = tuple(secrets)

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        cleaned = redact(message, self._secrets)
        if cleaned != message:
            record.msg, record.args = cleaned, None
        return True


def guard_logs(secrets: Sequence[str]) -> Callable[[], None]:
    """在 `httpx` / `httpcore` 的日志器上挂密钥过滤器；返回摘掉它的函数（可重复调用）。"""
    loggers = tuple(logging.getLogger(name) for name in _GUARDED_LOGGERS)
    secret_filter = _SecretFilter(secrets)
    for logger in loggers:
        logger.addFilter(secret_filter)

    def _remove() -> None:
        for logger in loggers:
            logger.removeFilter(secret_filter)

    return _remove


def build_client(settings: HttpClientSettings, timeout_s: float) -> httpx.AsyncClient:
    """一个渠道独占的 HTTP 客户端：走 `settings.http_proxy`、不读环境里的代理、不跟随重定向。"""
    waiting_s = timeout_s * _CONNECT_SHARE
    return RenewingClient(
        proxy=settings.http_proxy,
        timeout=httpx.Timeout(timeout_s, connect=waiting_s, pool=waiting_s),
        headers={"User-Agent": settings.http_user_agent},
        trust_env=False,
        follow_redirects=False,
    )


async def post_json(
    client: httpx.AsyncClient, url: str, payload: Mapping[str, Any], *, timeout_s: float
) -> HttpReply:
    """POST 一个 JSON 请求体；整个请求最多 `timeout_s` 秒。不抛网络异常。"""
    try:
        async with asyncio.timeout(timeout_s):
            response = await client.post(url, json=dict(payload))
    except (httpx.HTTPError, httpx.InvalidURL, TimeoutError) as exc:
        # 只留类型名：异常消息里可能带着地址
        return HttpReply(
            status=None,
            body=None,
            failure=type(exc).__name__,
            uncertain=not isinstance(exc, _NEVER_SENT),
        )
    return HttpReply(
        status=response.status_code,
        body=_json_object(response),
        retry_after_s=_retry_after_header(response),
    )


def _retry_after_header(response: httpx.Response) -> float | None:
    """`Retry-After` 头的秒数；没有、不是正的秒数（如日期写法）为 None。"""
    raw = response.headers.get("retry-after")
    if raw is None:
        return None
    try:
        seconds = float(raw.strip())
    except ValueError:
        return None
    return seconds if 0 < seconds < float("inf") else None


def _json_object(response: httpx.Response) -> Mapping[str, Any] | None:
    try:
        body = response.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def http_retryable(status: int) -> bool:
    """这个 HTTP 状态是否值得重试：限流、超时类与 5xx。"""
    return status in _RETRYABLE_STATUS or status >= _SERVER_ERROR_MIN


def http_uncertain(status: int) -> bool:
    """这个 HTTP 状态是否说明「请求可能已被对方处理」：网关超时（代理没等到上游的响应）。"""
    return status == _GATEWAY_TIMEOUT


def no_response(reply: HttpReply) -> SendResult:
    """没拿到响应：可重试；请求可能已经送达的（见 `HttpReply.uncertain`）标为结果未知。"""
    if reply.uncertain:
        return SendResult(
            ok=False,
            retryable=True,
            error=f"结果未知（请求已发出，未等到响应）: {reply.failure}",
            uncertain=True,
        )
    return SendResult(ok=False, retryable=True, error=f"请求未完成: {reply.failure}")
