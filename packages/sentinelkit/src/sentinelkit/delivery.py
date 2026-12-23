"""推送投递记录，以及推送对存储的全部要求（两个方法的窄协议）。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

__all__ = ["Delivery", "DeliveryStatus", "DeliveryStore"]

DeliveryStatus = Literal["sent", "failed", "skipped"]


@dataclass(frozen=True, slots=True)
class Delivery:
    """一条事件在一个渠道上的投递结果（每个 `(event_id, channel)` 只有一行，后写覆盖先写）。

    Attributes:
        event_id: `SentinelEvent.id`。
        channel: 渠道名："telegram" | "feishu" | "wecom"。
        status: sent 已送达；failed 重试耗尽仍失败；skipped 被渠道过滤（严重度 / 类别）或规则
            标记为不外推。三种都算「已处理」，重启后不再重发。
        attempts: 实际发送次数（skipped 为 0）。
        ts_ms: 最后一次尝试 / 判定的时刻。
        error: 失败的简短原因（不含令牌、不含 webhook 地址）；成功为 None。
    """

    event_id: str
    channel: str
    status: DeliveryStatus
    attempts: int
    ts_ms: int
    error: str | None = None


@runtime_checkable
class DeliveryStore(Protocol):
    """推送调度器需要的存储能力。方法都是同步的，调度器自己丢到线程里调用。"""

    def deliveries_for(self, event_ids: Sequence[str]) -> tuple[Delivery, ...]:
        """这些事件已有的投递记录，按 `(event_id, channel)` 升序；有记录即视为已处理、不再重发。"""
        ...

    def record_delivery(self, delivery: Delivery) -> None:
        """记录一条事件在一个渠道上的投递结果（主键 event_id + channel，后写覆盖先写）。"""
        ...
