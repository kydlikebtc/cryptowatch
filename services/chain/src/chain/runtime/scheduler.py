"""调度：固定间隔的主循环、常驻任务的看护。墙上时钟会被校时跳变，间隔一律按单调时钟算。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from common.logging import get_logger

__all__ = ["Sleep", "keep_running", "next_delay_s", "run_every"]

_log = get_logger(__name__)
Sleep = Callable[[float], Awaitable[None]]


def next_delay_s(elapsed_s: float, interval_s: float) -> float:
    """距下一轮还要等多久：从上一轮**开始**算起，上一轮超时则立即开始；截断在 `[0, interval_s]`。"""
    return min(interval_s, max(0.0, interval_s - elapsed_s))


async def run_every(
    job: Callable[[], Awaitable[object]],
    *,
    name: str,
    interval_s: float,
    stop: asyncio.Event,
    monotonic: Callable[[], float] = time.monotonic,
    beat: Callable[[], None] = lambda: None,
) -> int:
    """每隔 `interval_s` 跑一次 `job` 直到 `stop` 置位，返回轮数；单轮失败只记日志。

    每走完一轮（成败都算）调用一次 `beat`，看门狗靠它知道循环还在走。
    """
    rounds = 0
    while not stop.is_set():
        started_s = monotonic()
        rounds += 1
        try:
            await job()
        except Exception:
            _log.exception("round_failed", loop=name, round=rounds)
        beat()
        elapsed_s = monotonic() - started_s
        delay_s = next_delay_s(elapsed_s, interval_s)
        if elapsed_s > interval_s:
            _log.warning(
                "round_overran", loop=name, round=rounds, elapsed_s=round(elapsed_s, 2),
                interval_s=interval_s,
            )  # fmt: skip
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay_s)
        except TimeoutError:
            continue
    _log.info("loop_stopped", loop=name, rounds=rounds)
    return rounds


async def keep_running(
    name: str,
    start: Callable[[], Awaitable[object]],
    *,
    restart_s: float,
    sleep: Sleep = asyncio.sleep,
) -> None:
    """看护一个本不该结束的任务：抛异常或自己返回都记日志、隔一会儿重启；只有取消才结束。"""
    while True:
        try:
            await start()
        except Exception as exc:
            _log.exception("background_task_crashed", task=name, error=type(exc).__name__)
        else:
            _log.warning("background_task_exited", task=name)
        await sleep(restart_s)
