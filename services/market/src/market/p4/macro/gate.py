"""把一个宏观来源包成运行时认识的 `P4Source`：到时刻才请求、失败退避、记下可公开的原因。

运行时的调度器只有一种失败重试间隔（1 分钟），对一天一次的官方日程页太密；纳指又要赶在整点后
几十秒内取到刚收盘的那根条。所以调度器只负责「每隔 `check_s` 看一眼」，这里决定真的要不要请求。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Protocol

from common.logging import get_logger
from market.p4.macro.reasons import public_reason
from market.p4.macro.state import MacroState, SourceStatus
from market.p4.macro.wiring_rules import PaceRules
from netkit import SourceHealth

__all__ = ["GatedSource", "Pull", "Pulled"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class Pulled:
    """一次成功的采集。

    Attributes:
        written: 新写入的行数。
        next_ms: 下次该在什么时刻再来。
        sharp: True 表示早一点都没用（要等整点收盘），不套用到期判断的余量。
    """

    written: int
    next_ms: int
    sharp: bool = False


class Pull(Protocol):
    """闸门后面真正干活的部分：请求一次并落库。失败抛异常。"""

    async def run(self, now_ms: int) -> Pulled: ...

    def health(self) -> SourceHealth: ...

    async def aclose(self) -> None: ...


class GatedSource:
    """满足 `market.p4.api.P4Source`。调度器保证同一个源不会并发调用。"""

    def __init__(
        self, name: str, pull: Pull, pace: PaceRules, state: MacroState, *, slack_ms: int
    ) -> None:
        """
        Args:
            name: 来源名（"qqq"、"bitview"、"bea"…），也是状态键的后缀。
            slack_ms: 到期判断的余量，与调度器一致（半个主周期），免得因抖动晚一整轮。
        """
        self.name = f"macro.{name}"
        self.interval_s = pace.check_s
        self.timeout_s: float = pace.timeout_s
        self._source = name
        self._pull = pull
        self._pace = pace
        self._state = state
        self._slack_ms = slack_ms
        self._due_ms = 0
        self._failures = 0

    async def collect(self, now_ms: int) -> int:
        """到时刻就采集一次，返回新写入的行数；没到返回 0。失败原样抛出，由运行时记日志。"""
        if now_ms < self._due_ms:
            return 0
        try:
            async with asyncio.timeout(self.timeout_s):  # 停机时的取消不算失败，照常往外传
                pulled = await self._pull.run(now_ms)
        except Exception as exc:
            self._on_failure(now_ms, exc)
            raise
        self._failures = 0
        self._due_ms = pulled.next_ms - (0 if pulled.sharp else self._slack_ms)
        self._state.record(self._source, SourceStatus(True, now_ms))
        _log.info("macro_source_done", source=self._source, now_ms=now_ms, written=pulled.written,
                  next_in_s=(pulled.next_ms - now_ms) // 1000)  # fmt: skip
        return pulled.written

    def _on_failure(self, now_ms: int, exc: Exception) -> None:
        self._failures += 1
        delay_ms = self._pace.retry_ms(self._failures)
        self._due_ms = now_ms + delay_ms - self._slack_ms
        reason = public_reason(exc)
        self._state.record(self._source, SourceStatus(False, now_ms, reason))
        _log.warning("macro_source_backoff", source=self._source, now_ms=now_ms, reason=reason,
                     error=type(exc).__name__, failures=self._failures,
                     retry_in_s=delay_ms // 1000)  # fmt: skip

    def health(self) -> tuple[SourceHealth, ...]:
        """该来源的健康项。"""
        return (self._pull.health(),)

    async def aclose(self) -> None:
        """释放连接，可重复调用。"""
        await self._pull.aclose()
