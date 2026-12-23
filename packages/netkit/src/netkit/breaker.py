"""主机级限流熔断：某个主机返回 429 / 418 后，在封禁期内该主机的请求不再出网。

币安文档写明 429 之后继续请求会升级成 418，封禁时长从 2 分钟递增到 3 天；
所以一旦被限流，同一主机上排队中的其余请求必须一起停下，而不是各自再撞一次。
"""

from __future__ import annotations

from dataclasses import dataclass

from common.clock import Clock

__all__ = ["HostBlock", "HostBlocks"]

_MS_PER_S = 1000


@dataclass(frozen=True, slots=True)
class HostBlock:
    """一个主机当前的封禁：到期时刻与触发它的状态码。"""

    until_ms: int
    status: int


class HostBlocks:
    """各主机的封禁到期时刻。只在事件循环线程里使用。"""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._blocks: dict[str, HostBlock] = {}

    def block(self, host: str, *, seconds: float, status: int) -> HostBlock:
        """登记封禁；已有更晚到期的封禁时保留原来的。返回生效的那一条。"""
        candidate = HostBlock(self._clock.now_ms() + int(seconds * _MS_PER_S), status)
        current = self._blocks.get(host)
        chosen = candidate if current is None or candidate.until_ms > current.until_ms else current
        self._blocks = {**self._blocks, host: chosen}
        return chosen

    def active(self, host: str) -> tuple[HostBlock, float] | None:
        """该主机仍在生效的封禁与剩余秒数；没有或已到期返回 None（到期的顺手清掉）。"""
        current = self._blocks.get(host)
        if current is None:
            return None
        remaining_ms = current.until_ms - self._clock.now_ms()
        if remaining_ms <= 0:
            self._blocks = {h: b for h, b in self._blocks.items() if h != host}
            return None
        return current, remaining_ms / _MS_PER_S
