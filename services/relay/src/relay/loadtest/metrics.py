"""推送与送达的登记，以及由它算出的延迟分位与丢失。

推送方与接收方在同一个进程里，用同一个单调时钟：延迟从「发出写入请求之前」算到「这条连接读到事件」，
包含写入口的验签、校验、落盘与压测端自己的排队，所以是偏大的估计。
"""

from __future__ import annotations

import math
from collections.abc import Hashable, Sequence
from dataclasses import dataclass

__all__ = ["Deliveries", "DeliveryStats", "Latency", "summarize"]


@dataclass(frozen=True, slots=True)
class Latency:
    """单位毫秒；没有样本时为 None。"""

    count: int
    p50: float | None = None
    p95: float | None = None
    p99: float | None = None
    max: float | None = None


def summarize(samples_ms: Sequence[float]) -> Latency:
    """最近秩分位数：结果一定是真实出现过的样本。"""
    if not samples_ms:
        return Latency(0)
    ordered = sorted(samples_ms)

    def at(share: float) -> float:
        return round(ordered[max(0, math.ceil(share * len(ordered)) - 1)], 1)

    return Latency(len(ordered), at(0.50), at(0.95), at(0.99), round(ordered[-1], 1))


@dataclass(frozen=True, slots=True)
class DeliveryStats:
    pushes: int
    expected: int
    """每次推送时开着几条连接，逐次相加。"""
    received: int
    latency: Latency

    @property
    def lost(self) -> int:
        """该收到而没收到的。实时价只保留最新一条，收得慢时旧的会被新的覆盖，也算在这里。"""
        return self.expected - self.received


class Deliveries:
    """一级压力里某一类事件的登记。只在事件循环线程里用。"""

    def __init__(self) -> None:
        self._sent: dict[Hashable, float] = {}
        self._expected = 0
        self._samples_ms: list[float] = []

    def sent(self, key: Hashable, at_s: float, listeners: int) -> None:
        self._sent[key] = at_s
        self._expected += listeners

    def received(self, key: Hashable, at_s: float, listening_since_s: float) -> None:
        """登记一次送达；连上时补发的旧事件、别的级别推送的事件都不算。"""
        sent_s = self._sent.get(key)
        if sent_s is not None and listening_since_s <= sent_s:
            self._samples_ms.append((at_s - sent_s) * 1000)

    def summary(self) -> DeliveryStats:
        return DeliveryStats(
            pushes=len(self._sent),
            expected=self._expected,
            received=len(self._samples_ms),
            latency=summarize(self._samples_ms),
        )
