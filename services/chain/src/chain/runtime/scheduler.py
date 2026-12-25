"""调度：固定间隔的主循环、常驻任务的看护。墙上时钟会被校时跳变，短间隔一律按单调时钟算。

隔几小时才做一次的活例外，见 `run_by_clock`：单调时钟在主机休眠时停走，笔记本上可能几天都数不满。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from common.clock import Clock
from common.logging import get_logger

__all__ = ["Sleep", "keep_running", "next_delay_s", "run_by_clock", "run_every"]

_log = get_logger(__name__)
Sleep = Callable[[float], Awaitable[None]]
_CHECK_S = 60.0
"""多久看一次墙上时钟到没到点。"""
_LEAP_S = 86_400.0
"""两次检查之间墙钟一下走了超过这么久，就先不认它：多半是时钟错了。真睡了这么久的，晚一会儿也无妨。"""
_MS_PER_S = 1000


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


async def run_by_clock(
    job: Callable[[], Awaitable[object]],
    *,
    name: str,
    clock: Clock,
    interval_s: float,
    first_s: float,
    sleep: Sleep = asyncio.sleep,
) -> None:
    """按墙上时钟到点就做，直到被取消：启动后 `first_s` 做第一次，之后每次做完再隔 `interval_s`。

    睡着的时间也算数，醒来后第一次看就补上。第一次不等满一个间隔，否则服务总在间隔之内重启的话，
    这件事永远轮不到。`job` 抛出的异常原样传出去，由 `keep_running` 重来，再从 `first_s` 数起。

    与 `universe.loops.due_at` 规则不同：排行榜要赶在中继判它过期之前补取，时钟一不对就立刻做；清理
    不急，删了却找不回来，所以时钟往回拨时不立刻做，最多再等一轮；一下快了一天以上也不立刻做，
    `first_s` 之后再看。时钟错了比 `first_s` 还久、或启动时就是错的，这里防不住。
    """
    check_s, first = min(_CHECK_S, first_s, interval_s), True
    seen_ms = clock.now_ms()
    due_ms = seen_ms + _ms(first_s)
    while True:
        await sleep(check_s)
        now_ms = clock.now_ms()
        leapt_ms, seen_ms = now_ms - seen_ms, now_ms
        wait_s = first_s if first else interval_s
        due_ms = min(due_ms, now_ms + _ms(wait_s))  # 时钟往回校正过：别等它追上
        if now_ms < due_ms:
            continue
        # 平时不超过一分钟；大了是中间睡过去了，也可能是时钟被往前拨了
        late_s = round((now_ms - due_ms) / _MS_PER_S)
        if leapt_ms > _ms(_LEAP_S):
            _log.warning(
                "clock_job_postponed", job=name, first=first, leapt_s=round(leapt_ms / _MS_PER_S),
                late_s=late_s, retry_s=first_s, now_ms=now_ms,
            )  # fmt: skip
            due_ms = now_ms + _ms(first_s)
            continue
        _log.info("clock_job_due", job=name, first=first, late_s=late_s, interval_s=interval_s)
        await job()
        seen_ms, first = clock.now_ms(), False
        due_ms = seen_ms + _ms(interval_s)


def _ms(seconds: float) -> int:
    return round(seconds * _MS_PER_S)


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
