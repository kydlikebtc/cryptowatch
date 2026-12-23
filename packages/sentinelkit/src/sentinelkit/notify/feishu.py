"""飞书自定义机器人渠道（群 webhook）。

对照官方文档（open.feishu.cn「自定义机器人使用指南」，2026-12-23 核实）：

- 请求：`POST <webhook>`，`Content-Type: application/json`；webhook 形如
  `https://open.feishu.cn/open-apis/bot/v2/hook/<密钥>`，地址本身就是密钥，**绝不进日志**。
- 这里发富文本 `{"msg_type":"post","content":{"post":{"zh_cn":{"title":…,"content":[[…],…]}}}}`：
  `content` 是段落数组，每个段落是节点数组，文本节点 `{"tag":"text","text":…}`。
  不用 `text` 类型：那种正文里的 `<at user_id="all">` 会被解析成 @ 所有人；富文本里 @ 是单独的
  `at` 节点，文本节点只是文字。文本节点会不会也解析内嵌的 `<at>` 文档没有写明，所以再把文案里
  `<at` / `</at` 的尖括号换成全角，确保事件文案 @ 不了任何人。
- 签名校验（机器人开启了才需要）：请求体加 `timestamp`（**秒**，字符串，与当前时间相差不超过
  1 小时）与 `sign`。算法：以 `timestamp + "\\n" + 密钥` 作为 HMAC-SHA256 的**密钥**，对**空串**
  求值，再 Base64。每次发送（含重试）都重新取时间戳。
- 响应：`{"code":0,"msg":"success","data":{}}` 为成功。文档列出的错误码：9499 请求体格式错误、
  19021 签名不匹配或时间戳超出 1 小时、19022 来源 IP 不在白名单、19024 没有包含自定义关键词、
  11232 系统压力导致的限流。
- 限频：单租户单机器人 100 次 / 分钟、5 次 / 秒；请求体不超过 20 KB；文档建议避开整点与半点。

可重试：没拿到响应、HTTP 429 / 5xx、错误码 11232。其余错误码都是配置问题，重试也没用。
超过 100 次 / 分钟时具体返回什么码文档没有写（未核实），按上面的规则落到 HTTP 状态上判断。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from collections.abc import Callable, Mapping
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
from sentinelkit.notify.render import bullet_lines, render
from sentinelkit.notify.types import SendResult
from sentinelkit.notify.webhook import WebhookChannel

__all__ = ["build_feishu", "feishu_payload", "feishu_result", "feishu_sign"]

_CODE_OK: Final = 0
_RETRYABLE_CODES: Final = frozenset({11232})
"""系统压力导致的限流：稍后重试有意义。"""
_AT_TAG: Final = re.compile(r"<(?=/?at\b)", re.IGNORECASE)
_FULLWIDTH_LT: Final = "＜"
_MS_PER_S: Final = 1000
_DETAIL_CHARS: Final = 120


def feishu_sign(timestamp_s: int, secret: str) -> str:
    """签名：HMAC-SHA256(key = "{timestamp}\\n{secret}", msg = 空串) 的 Base64。"""
    key = f"{timestamp_s}\n{secret}".encode()
    return base64.b64encode(hmac.new(key, b"", hashlib.sha256).digest()).decode()


def _defuse(text: str) -> str:
    """让文案里的 `<at …>` 失效：把它的 `<` 换成全角，其余尖括号保持原样。"""
    return _AT_TAG.sub(_FULLWIDTH_LT, text)


def _paragraph(text: str) -> list[dict[str, str]]:
    return [{"tag": "text", "text": _defuse(text)}]


def feishu_payload(
    event: SentinelEvent,
    cat_names: Mapping[SentinelCat, str],
    *,
    secret: str | None = None,
    now_ms: int = 0,
) -> Mapping[str, Any]:
    """事件 → 富文本请求体；给了 `secret` 就按 `now_ms` 附上时间戳与签名。"""
    rendered = render(event, cat_names)
    context = () if rendered.context is None else (rendered.context,)
    lines = (*bullet_lines(rendered), *context, rendered.footer)
    post = {"title": _defuse(rendered.heading), "content": [_paragraph(line) for line in lines]}
    payload: dict[str, Any] = {"msg_type": "post", "content": {"post": {"zh_cn": post}}}
    if secret is None:
        return payload
    timestamp_s = now_ms // _MS_PER_S
    return {**payload, "timestamp": str(timestamp_s), "sign": feishu_sign(timestamp_s, secret)}


def feishu_result(reply: HttpReply) -> SendResult:
    """按自定义机器人的响应约定判定一次发送。"""
    if reply.status is None:
        return no_response(reply)
    body = reply.body or {}
    code = body.get("code")
    if code == _CODE_OK and not isinstance(code, bool):
        return SendResult(ok=True, status=reply.status)
    if code is None:
        detail = "响应不是预期的 JSON"
    else:
        detail = f"飞书错误码 {code} {body.get('msg') or ''!s:.{_DETAIL_CHARS}}".rstrip()
    return SendResult(
        ok=False,
        retryable=http_retryable(reply.status) or code in _RETRYABLE_CODES,
        status=reply.status,
        error=f"HTTP {reply.status} {detail}",
        retry_after_s=reply.retry_after_s,
        uncertain=http_uncertain(reply.status),
    )


def build_feishu(
    client: httpx.AsyncClient,
    *,
    webhook: str,
    secret: str | None,
    cat_names: Mapping[SentinelCat, str],
    timeout_s: float,
    now_ms: Callable[[], int],
) -> WebhookChannel:
    """组装飞书渠道；`secret` 为 None 表示机器人没开签名校验。"""
    hidden = (*secret_parts(webhook), *(() if secret is None else (secret,)))
    return WebhookChannel(
        "feishu",
        client,
        url=webhook,
        secrets=hidden,
        timeout_s=timeout_s,
        build_payload=lambda event: feishu_payload(
            event, cat_names, secret=secret, now_ms=now_ms()
        ),
        judge=feishu_result,
    )
