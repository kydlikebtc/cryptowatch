"""调度（规格 4.4）：每隔 `interval_s` 跑一轮；单轮失败只记日志，不影响下一轮。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from common.clock import Clock
from common.logging import get_logger

_log = get_logger(__name__)
_MS_PER_S = 1000


def next_delay_s(started_ms: int, now_ms: int, interval_s: float) -> float:
    """距下一轮还要等多久：间隔从上一轮**开始**算起；上一轮超时则立即开始。

    结果截断在 `[0, interval_s]`：系统时间被回拨时也最多等一个周期。
    """
    return min(interval_s, max(0.0, interval_s - (now_ms - started_ms) / _MS_PER_S))


async def run_forever(
    job: Callable[[], Awaitable[object]],
    *,
    interval_s: float,
    clock: Clock,
    stop: asyncio.Event,
) -> int:
    """循环执行 `job` 直到 `stop` 被置位；返回执行过的轮数。"""
    rounds = 0
    while not stop.is_set():
        started_ms = clock.now_ms()
        rounds += 1
        try:
            await job()
        except Exception:  # 单轮失败不影响下一轮
            _log.exception("round_failed", round=rounds)
        delay_s = next_delay_s(started_ms, clock.now_ms(), interval_s)
        _log.info("round_done", round=rounds, next_in_s=round(delay_s, 1))
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay_s)
        except TimeoutError:
            continue
    _log.info("scheduler_stopped", rounds=rounds)
    return rounds
