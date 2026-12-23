"""P4 采集源的调度：到期才拉、彼此隔离、不拖主循环。

主循环每轮调一次 `collect`：到期的源并发启动，最多等 `wait_s` 秒；没做完的留在后台继续，
做完之前不会重复启动。成功后隔该源自己的 `interval_s` 再拉，失败后隔 `retry_s` 重试。
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass

from common.logging import get_logger
from market.p4.api import P4Source
from netkit import SourceHealth

__all__ = ["SourceScheduler", "Timing"]

_log = get_logger(__name__)
_MS_PER_S = 1000


@dataclass(frozen=True, slots=True)
class Timing:
    """调度参数。

    Attributes:
        wait_s: 一轮最多等多久。
        retry_s: 失败后的重试间隔；比该源自己的周期长时按周期算。
        slack_ms: 到期判断的余量（半个主周期），避免调度抖动让一次采集整整晚一轮。
    """

    wait_s: float
    retry_s: int
    slack_ms: int


class SourceScheduler:
    """只在事件循环线程里用。"""

    def __init__(self, sources: Sequence[P4Source], timing: Timing) -> None:
        names = [source.name for source in sources]
        if len(names) != len(set(names)):
            raise ValueError(f"P4 采集源重名: {names}")
        self._sources = tuple(sources)
        self._timing = timing
        self._next_ms: dict[str, int] = {}
        self._running: dict[str, asyncio.Task[None]] = {}

    async def collect(self, now_ms: int) -> None:
        """启动到期的源并等一小会儿。源抛的异常都在 `_run` 里处理掉，不会传出来。"""
        for source in self._sources:
            due_ms = self._next_ms.get(source.name, 0) - self._timing.slack_ms
            if source.name in self._running or now_ms < due_ms:
                continue
            task = asyncio.create_task(self._run(source, now_ms), name=f"p4:{source.name}")
            self._running[source.name] = task
        if not self._running:
            return
        _, pending = await asyncio.wait(self._running.values(), timeout=self._timing.wait_s)
        if pending:
            _log.info("p4_sources_still_running", sources=sorted(self._running), now_ms=now_ms)

    async def _run(self, source: P4Source, now_ms: int) -> None:
        wait_s = source.interval_s
        try:
            async with asyncio.timeout(source.interval_s):  # 卡死的源不能永远占着位置
                written = await source.collect(now_ms)
            _log.debug("p4_source_done", source=source.name, written=written, now_ms=now_ms)
        except Exception as exc:
            wait_s = min(source.interval_s, self._timing.retry_s)
            _log.warning("p4_source_failed", source=source.name, now_ms=now_ms, retry_s=wait_s,
                         error=type(exc).__name__, detail=str(exc))  # fmt: skip
        finally:
            self._next_ms[source.name] = now_ms + wait_s * _MS_PER_S
            self._running.pop(source.name, None)

    def health(self) -> tuple[SourceHealth, ...]:
        """全部源的健康；某个源报不出来只少它那几项。"""
        out: list[SourceHealth] = []
        for source in self._sources:
            try:
                out.extend(source.health())
            except Exception as exc:
                _log.warning("p4_source_health_failed", source=source.name,
                             error=type(exc).__name__)  # fmt: skip
        return tuple(out)

    async def aclose(self) -> None:
        """取消还在跑的采集并关闭全部源；单个失败只记日志。"""
        running = tuple(self._running.values())
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        for source in self._sources:
            try:
                await source.aclose()
            except Exception:
                _log.exception("p4_source_close_failed", source=source.name)
