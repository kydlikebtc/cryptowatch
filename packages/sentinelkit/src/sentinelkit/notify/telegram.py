"""Telegram Bot 渠道（`sendMessage`）。

对照官方文档（core.telegram.org/bots/api 与 /bots/faq，2026-12-23 核实）：

- 请求：`POST https://api.telegram.org/bot<token>/sendMessage`，参数可用 JSON 请求体传。
  令牌在 URL 路径里，所以这个地址**绝不进日志**。
- 参数：`chat_id`（整数或字符串）、`text`（实体解析后 1–4096 个字符）、`parse_mode`、
  `link_preview_options`（`{"is_disabled": true}` 关掉链接预览）。
- 这里用 `parse_mode=HTML`：文档要求把不属于标签的 `<`、`>`、`&` 换成 `&lt;` `&gt;` `&amp;`，
  除此之外没有需要转义的字符——比 MarkdownV2 那一长串必须逐个反斜杠转义的符号稳妥得多。
  事件文案全部先转义再拼接，只有我们自己加的 `<b>` / `<i>` 是标签，文案里的尖括号、星号、
  下划线、方括号都按字面显示，注入不了格式或链接。
- 响应：JSON 对象，`ok` 为 true 表示成功；失败时带 `error_code`、`description`，
  超过频率限制时另带 `parameters.retry_after`（还要等多少秒）。
- 限频（FAQ）：同一个会话每秒不超过 1 条（允许短时突发，持续超出会收到 429）；
  同一个群每分钟不超过 20 条；群发合计约每秒 30 条。哨兵每小时的事件数远低于此，
  偶发的 429 由 dispatcher 按 `retry_after` 退避重试。

可重试：没拿到响应、HTTP 429 / 5xx、带 `retry_after` 的。其余（400 参数错、401 令牌无效、
403 机器人被踢出或被拉黑）重试也没用。
"""

from __future__ import annotations

import html
from collections.abc import Mapping
from typing import Any, Final
from urllib.parse import quote

import httpx

from contract import SentinelCat, SentinelEvent
from sentinelkit.notify.http import HttpReply, http_retryable, http_uncertain, no_response
from sentinelkit.notify.render import bullet_lines, render
from sentinelkit.notify.types import SendResult
from sentinelkit.notify.webhook import WebhookChannel

__all__ = [
    "TELEGRAM_API_URL",
    "build_telegram",
    "telegram_payload",
    "telegram_result",
    "telegram_url",
]

TELEGRAM_API_URL: Final = "https://api.telegram.org"
_OK_MIN: Final = 200
_OK_MAX: Final = 300
_DETAIL_CHARS: Final = 120
_MIN_SECRET_CHARS: Final = 6


def telegram_url(token: str, base_url: str = TELEGRAM_API_URL) -> str:
    """`sendMessage` 的完整地址（含令牌）。"""
    return f"{base_url.rstrip('/')}/bot{token}/sendMessage"


def _escape(text: str) -> str:
    return html.escape(text, quote=False)


def telegram_payload(
    event: SentinelEvent, chat_id: str, cat_names: Mapping[SentinelCat, str]
) -> Mapping[str, Any]:
    """事件 → `sendMessage` 的请求体：标题加粗、背景行斜体，其余按字面。"""
    rendered = render(event, cat_names)
    context = () if rendered.context is None else (f"<i>{_escape(rendered.context)}</i>",)
    parts = (
        f"<b>{_escape(rendered.heading)}</b>",
        *(_escape(line) for line in bullet_lines(rendered)),
        *context,
        _escape(rendered.footer),
    )
    return {
        "chat_id": chat_id,
        "text": "\n".join(parts),
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    }


def _retry_after(body: Mapping[str, Any]) -> float | None:
    parameters = body.get("parameters")
    value = parameters.get("retry_after") if isinstance(parameters, dict) else None
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return None
    return float(value)


def telegram_result(reply: HttpReply) -> SendResult:
    """按 Bot API 的响应约定判定一次发送。"""
    if reply.status is None:
        return no_response(reply)
    body = reply.body or {}
    if _OK_MIN <= reply.status < _OK_MAX and body.get("ok") is True:
        return SendResult(ok=True, status=reply.status)
    retry_after = _retry_after(body) or reply.retry_after_s
    description = str(body.get("description") or "响应不是预期的 JSON")[:_DETAIL_CHARS]
    return SendResult(
        ok=False,
        retryable=http_retryable(reply.status) or retry_after is not None,
        status=reply.status,
        error=f"HTTP {reply.status} {description}",
        retry_after_s=retry_after,
        uncertain=http_uncertain(reply.status),
    )


def _token_secrets(token: str) -> tuple[str, ...]:
    """令牌需要遮蔽的写法：原样、百分号编码后的、以及冒号后面真正保密的那一段。"""
    tail = token.partition(":")[2]
    extra = (tail,) if len(tail) >= _MIN_SECRET_CHARS else ()
    return (token, quote(token, safe=""), *extra)


def build_telegram(
    client: httpx.AsyncClient,
    *,
    token: str,
    chat_id: str,
    cat_names: Mapping[SentinelCat, str],
    timeout_s: float,
    base_url: str = TELEGRAM_API_URL,
) -> WebhookChannel:
    """组装 Telegram 渠道。`base_url` 只给测试用（指向不存在的主机）。"""
    return WebhookChannel(
        "telegram",
        client,
        url=telegram_url(token, base_url),
        secrets=_token_secrets(token),
        timeout_s=timeout_s,
        build_payload=lambda event: telegram_payload(event, chat_id, cat_names),
        judge=telegram_result,
    )
