"""调度（规格 4.4）：每隔 `interval_s` 跑一轮；单轮失败只记日志，不影响下一轮。

一轮要跑几分钟，比容器的停机宽限长得多：`stop` 置位时不等它跑完，取消掉、限时等它收尾。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any, Final

from common.clock import Clock
from common.logging import get_logger

_log = get_logger(__name__)
_MS_PER_S = 1000

CANCEL_GRACE_S: Final = 10.0
"""停机时等被取消的一轮收尾的上限。

必须明显小于容器的停机宽限（compose 的 `stop_grace_period`，20 秒）：之后还要关客户端、关库。
"""


def next_delay_s(started_ms: int, now_ms: int, interval_s: float) -> float:
    """距下一轮还要等多久：间隔从上一轮**开始**算起；上一轮超时则立即开始。

    结果截断在 `[0, interval_s]`：系统时间被回拨时也最多等一个周期。
    """
    return min(interval_s, max(0.0, interval_s - (now_ms - started_ms) / _MS_PER_S))


async def run_forever(
    job: Callable[[], Awaitable[float | None]],
    *,
    interval_s: float,
    clock: Clock,
    stop: asyncio.Event,
    cancel_grace_s: float = CANCEL_GRACE_S,
    beat: Callable[[], None] = lambda: None,
) -> int:
    """循环执行 `job` 直到 `stop` 被置位；返回开始过的轮数（含被停机打断的那一轮）。

    `job` 返回秒数表示这一轮没成、想提前重试：从这一轮**结束**起等这么久，但不超过一个周期。
    返回 None 或抛异常都按周期来。
    `stop` 在一轮途中置位时取消这一轮，最多等它收尾 `cancel_grace_s` 秒，然后正常返回。
    每走完一轮（成败都算）调用一次 `beat`，看门狗靠它知道循环还在走。
    """
    rounds = 0
    while not stop.is_set():
        started_ms = clock.now_ms()
        rounds += 1
        finished, retry_in_s = await _run_round(job, rounds, stop, cancel_grace_s)
        if not finished:
            break
        beat()
        if retry_in_s is None:
            delay_s = next_delay_s(started_ms, clock.now_ms(), interval_s)
        else:
            delay_s = min(retry_in_s, interval_s)
        _log.info(
            "round_done",
            round=rounds,
            next_in_s=round(delay_s, 1),
            early_retry=retry_in_s is not None,
        )
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay_s)
        except TimeoutError:
            continue
    _log.info("scheduler_stopped", rounds=rounds)
    return rounds


async def _run_round(
    job: Callable[[], Awaitable[float | None]],
    round_no: int,
    stop: asyncio.Event,
    cancel_grace_s: float,
) -> tuple[bool, float | None]:
    """让一轮与停机信号赛跑，返回（是否跑完，`job` 的返回值）。失败也算跑完，返回值为 None。"""

    async def call() -> float | None:
        return await job()

    running = asyncio.create_task(call(), name=f"round:{round_no}")
    stopping = asyncio.create_task(stop.wait(), name="round_stop")
    try:
        await asyncio.wait({running, stopping}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        # 停机信号先到，或外层任务自己被取消：两种都要把这一轮收干净；后一种的取消随后继续往外抛。
        stopping.cancel()
        finished = running.done()
        if not finished:
            reason = "stop" if stop.is_set() else "cancelled"
            await _interrupt(running, round_no, reason, cancel_grace_s)
        retry_in_s = _settle(running, round_no, interrupted=not finished)
        await asyncio.gather(stopping, return_exceptions=True)
    return finished, retry_in_s


async def _interrupt(
    running: asyncio.Task[Any], round_no: int, reason: str, grace_s: float
) -> None:
    """取消这一轮并限时等它收尾；到点还没结束就放弃，不能让退出卡在它身上。"""
    started_s = time.monotonic()
    _log.info("round_stopping", round=round_no, reason=reason, grace_s=grace_s)
    running.cancel()
    await asyncio.wait({running}, timeout=grace_s)
    cleanup_s = round(time.monotonic() - started_s, 2)
    if not running.done():
        _log.error("round_abandoned", round=round_no, reason=reason, grace_s=grace_s)
        return
    if running.cancelled():
        outcome = "cancelled"
    else:
        outcome = "finished" if running.exception() is None else "failed"
    _log.info(
        "round_interrupted", round=round_no, reason=reason, outcome=outcome, cleanup_s=cleanup_s
    )


def _settle(
    running: asyncio.Task[float | None], round_no: int, *, interrupted: bool
) -> float | None:
    """取这一轮的返回值；以异常结束时记日志，不影响下一轮，也不影响停机。"""
    if not running.done() or (interrupted and running.cancelled()):
        return None  # 已放弃，或就是我们取消的
    try:
        return running.result()
    except (Exception, asyncio.CancelledError):  # 没人取消却冒出来的取消，也只算这一轮失败
        _log.exception("round_failed", round=round_no, interrupted=interrupted)
        return None
