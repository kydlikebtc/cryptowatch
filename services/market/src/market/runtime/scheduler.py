"""调度：每隔 `interval_s` 跑一轮；单轮失败只记日志，不影响下一轮；`stop` 置位即退出。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from common.clock import Clock
from common.logging import get_logger

__all__ = ["next_delay_s", "run_forever"]

_log = get_logger(__name__)


def next_delay_s(elapsed_s: float, interval_s: float) -> float:
    """距下一轮还要等多久：间隔从上一轮**开始**算起；上一轮超时则立即开始。

    结果截断在 `[0, interval_s]`：无论已用时长算成什么，最多等一个周期。
    """
    return min(interval_s, max(0.0, interval_s - elapsed_s))


async def run_forever(
    job: Callable[[], Awaitable[object]],
    *,
    interval_s: float,
    clock: Clock,
    stop: asyncio.Event,
    monotonic: Callable[[], float] = time.monotonic,
    beat: Callable[[], None] = lambda: None,
) -> int:
    """循环执行 `job` 直到 `stop` 被置位；返回执行过的轮数。

    一轮用了多久按单调时钟 `monotonic` 计（墙上时钟会被 NTP 回拨 / 跳变，不能拿来算间隔）；
    `clock` 只用于日志里的时刻。每走完一轮（成败都算）调用一次 `beat`，看门狗靠它知道循环还在走。
    """
    rounds = 0
    while not stop.is_set():
        started_s = monotonic()
        rounds += 1
        try:
            await job()
        except Exception:  # 单轮失败不影响下一轮
            _log.exception("round_failed", round=rounds)
        beat()
        delay_s = next_delay_s(monotonic() - started_s, interval_s)
        _log.info("round_done", round=rounds, next_in_s=round(delay_s, 1), at_ms=clock.now_ms())
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay_s)
        except TimeoutError:
            continue
    _log.info("scheduler_stopped", rounds=rounds)
    return rounds
