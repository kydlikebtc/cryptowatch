"""假采集器的公共部分：可以按方法名注入失败或挂起，并记录每次调用。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field

from chain.domain import SourceHealth
from chain.testing.clock import ManualClock
from netkit import CollectorError

__all__ = ["FakeSource", "replay_then_wait"]


@dataclass(slots=True)
class FakeSource:
    """假数据源。

    Attributes:
        source: `health().source`。
        fail: 这些方法名被调用时抛 `CollectorError`。
        hang: 这些方法名被调用时一直挂起（测时间预算）。
        ok: `health()` 自报是否可用。
        calls: 调用记录 `(方法名, 参数…)`。
        closed: `aclose()` 被调了几次。
    """

    source: str
    clock: ManualClock
    fail: set[str] = field(default_factory=set)
    hang: set[str] = field(default_factory=set)
    ok: bool = True
    calls: list[tuple[object, ...]] = field(default_factory=list)
    closed: int = 0

    async def _enter(self, name: str, *args: object) -> None:
        self.calls.append((name, *args))
        if name in self.hang:
            await asyncio.Event().wait()
        if name in self.fail:
            raise CollectorError(f"{self.source} {name} 失败")

    def called(self, name: str) -> list[tuple[object, ...]]:
        """某方法的全部调用记录。"""
        return [call for call in self.calls if call[0] == name]

    def health(self) -> SourceHealth:
        """按 `ok` 自报；`ok` 时最近成功时刻为现在。"""
        return SourceHealth(
            source=self.source,
            ok=self.ok,
            last_ok_ms=self.clock.now_ms() if self.ok else None,
            latency_ms=12 if self.ok else None,
            error=None if self.ok else "连续失败",
        )

    async def aclose(self) -> None:
        """可重复调用。"""
        self.closed += 1


async def replay_then_wait[T](items: Sequence[T]) -> AsyncIterator[T]:
    """依次产出 `items` 后一直等着（真实的流只有取消才结束）。"""
    for item in items:
        await asyncio.sleep(0)
        yield item
    await asyncio.Event().wait()
