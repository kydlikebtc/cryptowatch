"""企业微信群机器人渠道（消息推送 webhook）。

对照官方文档（developer.work.weixin.qq.com/document/path/91770 与全局错误码 90313，
2026-12-23 核实）：

- 请求：`POST https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=<密钥>`，JSON 请求体；
  密钥在查询串里，所以这个地址**绝不进日志**。
- 这里发纯文本 `{"msgtype":"text","text":{"content":…}}`，`content` 最长 2048 **字节**（UTF-8）。
  不用 `markdown` 类型：那种正文会解析标题、加粗、链接、`<font color>`，事件文案里的符号会被当成
  格式；纯文本里一切按字面显示，@ 成员走单独的 `mentioned_list` 字段（这里不传）。
- 响应：`{"errcode":0,"errmsg":"ok"}` 为成功。全局错误码表：-1 系统繁忙（建议稍候重试，不超过
  3 次）、45009 接口调用超过频率限制、45033 并发调用超过限制、93000 webhook 地址不合法或机器人
  已被移出群、93004 机器人被停用、93008 不在群里、40008 / 40058 / 44004 参数错误。
  文档提醒按 `errcode` 判断，不要依赖 `errmsg`。
- 限频：每个机器人每分钟不超过 20 条。

可重试：没拿到响应、HTTP 429 / 5xx、错误码 -1 / 45009 / 45033。其余重试也没用。
正文里的「@all」字样会不会被当成提醒全员，文档没有写明（未核实）；纯文本类型下按字面处理。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

import httpx

from contract import SentinelCat, SentinelEvent
from sentinelkit.notify.http import (
    HttpReply,
    http_retryable,
    http_uncertain,
    no_response,
    secret_parts,
)
from sentinelkit.notify.render import fit_utf8, render
from sentinelkit.notify.types import SendResult
from sentinelkit.notify.webhook import WebhookChannel

__all__ = ["WECOM_TEXT_MAX_BYTES", "build_wecom", "wecom_payload", "wecom_result"]

WECOM_TEXT_MAX_BYTES: Final = 2048
_CODE_OK: Final = 0
_RETRYABLE_CODES: Final = frozenset({-1, 45009, 45033})
"""系统繁忙、频率超限、并发超限：稍后重试有意义。"""
_DETAIL_CHARS: Final = 120


def wecom_payload(event: SentinelEvent, cat_names: Mapping[SentinelCat, str]) -> Mapping[str, Any]:
    """事件 → 纯文本请求体（按字节收紧到上限以内）。"""
    content = fit_utf8(render(event, cat_names), WECOM_TEXT_MAX_BYTES)
    return {"msgtype": "text", "text": {"content": content}}


def wecom_result(reply: HttpReply) -> SendResult:
    """按群机器人的响应约定判定一次发送（只看 `errcode`）。"""
    if reply.status is None:
        return no_response(reply)
    body = reply.body or {}
    code = body.get("errcode")
    if code == _CODE_OK and not isinstance(code, bool):
        return SendResult(ok=True, status=reply.status)
    if code is None:
        detail = "响应不是预期的 JSON"
    else:
        detail = f"企业微信错误码 {code} {body.get('errmsg') or ''!s:.{_DETAIL_CHARS}}".rstrip()
    return SendResult(
        ok=False,
        retryable=http_retryable(reply.status) or code in _RETRYABLE_CODES,
        status=reply.status,
        error=f"HTTP {reply.status} {detail}",
        retry_after_s=reply.retry_after_s,
        uncertain=http_uncertain(reply.status),
    )


def build_wecom(
    client: httpx.AsyncClient,
    *,
    webhook: str,
    cat_names: Mapping[SentinelCat, str],
    timeout_s: float,
) -> WebhookChannel:
    """组装企业微信渠道。"""
    return WebhookChannel(
        "wecom",
        client,
        url=webhook,
        secrets=secret_parts(webhook),
        timeout_s=timeout_s,
        build_payload=lambda event: wecom_payload(event, cat_names),
        judge=wecom_result,
    )
