"""推送通道的类型与协议（P2 规格 4.4；地基阶段定稿，**不许改签名**）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from contract import SentinelEvent
from market.sentinel.types import ChannelName

__all__ = ["Channel", "SendResult"]


@dataclass(frozen=True, slots=True)
class SendResult:
    """一次发送的结果。

    Attributes:
        ok: 渠道确认已接收（HTTP 成功且响应体里的业务码表示成功）。
        retryable: 失败是否值得重试：网络错误、超时、429、5xx 为 True；鉴权失败、参数错误、
            机器人被移出群等为 False（重试也没用，直接记为 failed）。`ok=True` 时为 False。
        status: HTTP 状态码；没拿到响应为 None。
        error: 失败的简短原因（**不含令牌、不含 webhook 地址**，可含渠道返回的错误码）；
            成功为 None。
        retry_after_s: 渠道要求的等待秒数（如 Telegram 429 的 `retry_after`、HTTP 的
            `Retry-After` 头）；没有为 None。
        uncertain: 结果未知——请求已经发出去，但没等到响应（读超时、连接中途断开、网关超时），
            对方可能已经处理。三家的 webhook 都不是幂等的，这种失败至多重发
            `notify.uncertain_retries` 次，之后不再补发（评审 S-07）。`ok=True` 时为 False。
    """

    ok: bool
    retryable: bool = False
    status: int | None = None
    error: str | None = None
    retry_after_s: float | None = None
    uncertain: bool = False


@runtime_checkable
class Channel(Protocol):
    """一个推送渠道（Telegram Bot、飞书自定义机器人、企业微信群机器人）。

    实现方在各自模块里（`telegram.py` / `feishu.py` / `wecom.py`）先核实官方文档再写；
    把事件格式化成该渠道的消息体是渠道自己的事（标题 + 要点行 + 上下文行，纯文本或该渠道的
    富文本，不用预排版大段文本）。令牌与 webhook 只从 `Settings` 读，任何日志与异常信息里都
    不许出现。
    """

    @property
    def name(self) -> ChannelName:
        """渠道名。"""
        ...

    async def send(self, event: SentinelEvent) -> SendResult:
        """发送一条事件，**只发一次、不重试**（重试与退避由 dispatcher 负责）。

        不向外抛网络异常：超时、连接失败、非 2xx、业务码失败都折成 `SendResult(ok=False, …)`。
        """
        ...

    async def aclose(self) -> None:
        """释放连接，可重复调用。"""
        ...
