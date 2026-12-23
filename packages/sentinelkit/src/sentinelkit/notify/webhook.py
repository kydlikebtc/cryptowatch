"""三个推送渠道共用的骨架：独占一个 HTTP 客户端，发一次 JSON，把响应交给渠道自己的判定函数。

各渠道（`telegram` / `feishu` / `wecom`）只提供两个纯函数：事件 → 请求体、响应 → `SendResult`，
再由各自的 `build_*` 组装成一个 `WebhookChannel`。这里统一保证 `Channel` 协议的三条约定：
只发一次、不向外抛异常、任何日志与错误信息里都没有令牌与地址。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any

import httpx

from common.logging import get_logger
from contract import SentinelEvent
from sentinelkit.config import ChannelName
from sentinelkit.notify.http import HttpReply, guard_logs, post_json, redact
from sentinelkit.notify.types import SendResult

__all__ = ["BuildPayload", "Judge", "WebhookChannel"]

_log = get_logger(__name__)

BuildPayload = Callable[[SentinelEvent], Mapping[str, Any]]
"""事件 → 该渠道的 JSON 请求体。"""
Judge = Callable[[HttpReply], SendResult]
"""HTTP 结果 → 发送结果（按该渠道官方文档的成功 / 错误码判定）。"""


class WebhookChannel:
    """`sentinelkit.notify.types.Channel` 的通用实现。"""

    def __init__(
        self,
        name: ChannelName,
        client: httpx.AsyncClient,
        *,
        url: str,
        secrets: Sequence[str],
        timeout_s: float,
        build_payload: BuildPayload,
        judge: Judge,
    ) -> None:
        """
        Args:
            client: 本渠道独占的客户端，`aclose()` 时关闭。
            url: 完整的请求地址（含令牌 / webhook 密钥，**不进任何日志**）。
            secrets: 需要从日志与错误信息里遮蔽的字符串（令牌、地址及其承载密钥的片段）。
            timeout_s: 单次请求的总时限（规则文件 `notify.timeout_s`）。
        """
        self._name: ChannelName = name
        self._client = client
        self._url = url
        self._secrets = tuple(secrets)
        self._timeout_s = timeout_s
        self._build_payload = build_payload
        self._judge = judge
        self._unguard = guard_logs(self._secrets)
        self._log = _log.bind(channel=name)

    @property
    def name(self) -> ChannelName:
        return self._name

    async def send(self, event: SentinelEvent) -> SendResult:
        """见 `Channel.send`：只发一次，任何失败都折成 `SendResult(ok=False, …)`。"""
        try:
            payload = self._build_payload(event)
            reply = await post_json(self._client, self._url, payload, timeout_s=self._timeout_s)
            result = self._judge(reply)
        except Exception as exc:  # 排版 / 判定里的程序错误也不许带着地址冒出去
            detail = redact(str(exc), self._secrets)
            self._log.error(
                "notify_channel_crashed", event_id=event.id, error=type(exc).__name__, detail=detail
            )
            return SendResult(ok=False, retryable=False, error=f"内部错误: {type(exc).__name__}")
        if result.error is not None:
            result = replace(result, error=redact(result.error, self._secrets))
        self._record(event, result)
        return result

    async def aclose(self) -> None:
        """关闭客户端并摘掉日志过滤器；可重复调用。"""
        self._unguard()
        await self._client.aclose()

    def _record(self, event: SentinelEvent, result: SendResult) -> None:
        fields = {
            "event_id": event.id,
            "rule_id": event.rule_id,
            "severity": event.severity,
            "status": result.status,
        }
        if result.ok:
            self._log.info("notify_sent", **fields)
            return
        self._log.warning(
            "notify_send_failed",
            **fields,
            error=result.error,
            retryable=result.retryable,
            retry_after_s=result.retry_after_s,
        )
