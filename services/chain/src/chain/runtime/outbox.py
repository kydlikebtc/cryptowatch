"""发布：一轮的块并发上报，到点没发完就放弃；没发出去的留着，下一轮没有更新的就补发。"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any, Protocol

from chain.domain import SourceHealth
from common.clock import Clock
from common.logging import get_logger
from contract import BlockEnvelope, FrozenModel, build_envelope

__all__ = ["SRC_RELAY", "Outbox", "PublisherLike"]

_log = get_logger(__name__)
SRC_RELAY = "relay.ingest"


class PublisherLike(Protocol):
    """`publish.Publisher` 里运行时要用的部分。"""

    async def publish(self, envelope: BlockEnvelope[Any]) -> bool: ...


class Outbox:
    """两条车道共用。

    慢车道的块 5 分钟才有一份：中继短暂不可用（或发版时比本服务晚一步）的话，下一轮快车道就
    把它补发出去，不用再等 5 分钟。
    """

    def __init__(self, publisher: PublisherLike, clock: Clock) -> None:
        self._publisher = publisher
        self._clock = clock
        self._unsent: dict[str, BlockEnvelope[Any]] = {}
        self._sending: set[str] = set()
        self._last_ok_ms: int | None = None

    async def send(
        self,
        blocks: Mapping[str, FrozenModel],
        *,
        generated_ms: int,
        cadence_s: int,
        timeout_s: float,
    ) -> bool:
        """发布这些块（连同之前没发出去的）；返回**这一批新块**是否全部成功。不抛异常。"""
        # 序列化与摘要在线程里做：全景图有几百 KB
        fresh = await asyncio.to_thread(
            lambda: {
                name: build_envelope(name, block, generated_ms=generated_ms, cadence_s=cadence_s)
                for name, block in blocks.items()
            }
        )
        for name in fresh:
            self._unsent.pop(name, None)
        older = {n: e for n, e in self._unsent.items() if n not in self._sending}
        batch = {**older, **fresh}
        for name in older:
            del self._unsent[name]
        if not batch:
            return True
        failed = await self._send_all(batch, timeout_s)
        for name in failed:
            self._unsent.setdefault(name, batch[name])
        if len(failed) < len(batch):
            self._last_ok_ms = self._clock.now_ms()
        if failed:
            _log.warning("blocks_not_published", failed=failed, sent=len(batch) - len(failed))
        return not set(failed) & fresh.keys()

    def health(self) -> tuple[SourceHealth, ...]:
        """有块没发出去时的一条异常；都发出去了为空。"""
        if not self._unsent:
            return ()
        names = "、".join(sorted(self._unsent))
        return (
            SourceHealth(
                SRC_RELAY, ok=False, last_ok_ms=self._last_ok_ms, error=f"未能发布: {names}"
            ),
        )

    async def _send_all(
        self, batch: Mapping[str, BlockEnvelope[Any]], timeout_s: float
    ) -> list[str]:
        """并发发布，返回没成功的块名。"""
        tasks = {
            name: asyncio.create_task(self._publisher.publish(envelope), name=f"publish:{name}")
            for name, envelope in batch.items()
        }
        self._sending |= tasks.keys()
        try:
            await asyncio.wait(tasks.values(), timeout=timeout_s)
        finally:
            self._sending -= tasks.keys()
            late = [name for name, task in tasks.items() if not task.done()]
            for name in late:
                tasks[name].cancel()
            results = await asyncio.gather(*tasks.values(), return_exceptions=True)
        if late:
            _log.warning("publish_deadline_exceeded", blocks=late, timeout_s=round(timeout_s, 1))
        return [name for name, ok in zip(tasks, results, strict=True) if ok is not True]
