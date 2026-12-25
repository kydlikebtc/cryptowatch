"""常驻循环的公共写法：出错记日志、隔一会儿重来，只有取消才结束。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from common.clock import Clock
from common.logging import get_logger

__all__ = [
    "ClockReading",
    "Due",
    "due_at",
    "every",
    "follow",
    "read_clocks",
    "slept_ms",
    "supervise",
]

_log = get_logger(__name__)
_RESTART_S: Final = 5.0
"""循环异常退出后隔多久重来（运行参数，不是业务阈值）。"""
_ASLEEP_MS: Final = 10_000
"""墙钟比循环时间多走这么多才算睡过，再小的当作校时。

机器醒着时两个钟走得一样快，循环被堵住也不例外，所以不用留很宽。要比中继认睡眠的门槛（两轮之间多出
30 秒，见 `OpsTiming.asleep_s`）窄：它认出来就重新开始宽限倒计时，这边却没认出来的话，会赶不上。
"""

Step = Callable[[], Awaitable[object]]


@dataclass(frozen=True, slots=True)
class ClockReading:
    """同一瞬间两个钟的读数：墙钟照走，循环时间在系统睡眠时不走。"""

    wall_ms: int
    loop_ms: int


def read_clocks(clock: Clock) -> ClockReading:
    """读一次两个钟；只能在事件循环里调用。"""
    return ClockReading(clock.now_ms(), round(asyncio.get_running_loop().time() * 1000))


def slept_ms(before: ClockReading | None, now: ClockReading) -> int:
    """两次读数之间系统睡了多久；没睡过、或没有上一次读数时为 0。

    只看墙钟晚了多少分不清「睡过去了」和「上一次做得太久」，所以拿两个钟相减。
    """
    if before is None:
        return 0
    extra_ms = (now.wall_ms - before.wall_ms) - (now.loop_ms - before.loop_ms)
    return extra_ms if extra_ms > _ASLEEP_MS else 0


@dataclass(frozen=True, slots=True)
class Due:
    """到点了。

    Attributes:
        why: `first` 从没做过；`on_time` 一直醒着等到了点；`overslept` 上次检查之后系统睡过一觉，
            刚醒；`clock_back` 墙钟被往回拨过，没法再按原来的起点数。
        late_ms: 比该做的时刻晚了多少。
    """

    why: Literal["first", "on_time", "overslept", "clock_back"]
    late_ms: int


def due_at(now_ms: int, since_ms: int | None, *, wait_ms: int, slept: bool) -> Due | None:
    """按墙钟判断到没到点；没到返回 None。给「隔很久做一次、别处又按墙钟判断它过期」的任务用。

    系统睡眠时循环时间不走、墙钟照走：一次睡满 `wait_ms` 的话，醒来还要把剩下的数完，早就过期了。
    所以调用方每隔一小会儿来问一次，而不是睡到点。

    Args:
        since_ms: 从哪个时刻（墙钟）开始数；None 表示还没做过。
        slept: 上次来问之后系统是不是睡过（见 `slept_ms`）。
    """
    if since_ms is None:
        return Due("first", 0)
    if now_ms < since_ms:
        return Due("clock_back", 0)
    late_ms = now_ms - since_ms - wait_ms
    if late_ms < 0:
        return None
    return Due("overslept" if slept else "on_time", late_ms)


async def supervise(name: str, run: Step) -> None:
    """反复运行 `run`；抛异常或意外返回都不影响别的循环。"""
    while True:
        try:
            await run()
            _log.warning("hl_universe_loop_ended", loop=name)
        except Exception:
            _log.exception("hl_universe_loop_failed", loop=name)
        await asyncio.sleep(_RESTART_S)


async def every(seconds: float, step: Step) -> None:
    """每隔 `seconds` 秒做一次 `step`（先等再做）；单次失败只记日志，不打乱节奏。"""
    while True:
        await asyncio.sleep(seconds)
        try:
            await step()
        except Exception:
            _log.exception("hl_universe_step_failed", interval_s=seconds)


async def follow(
    targets: Callable[[], Sequence[str]],
    changed: asyncio.Event,
    read: Callable[[Sequence[str]], Awaitable[None]],
) -> None:
    """一直读当前名单的订阅；`changed` 置位时停掉旧的、换成新名单。

    名单为空时只等变化。`read` 抛出异常或自己结束时返回给 `supervise`，由它隔一会儿重来。
    """
    while True:
        changed.clear()
        current = targets()
        if not current:
            await changed.wait()
            continue
        reader = asyncio.ensure_future(read(current))
        waiter = asyncio.ensure_future(changed.wait())
        try:
            await asyncio.wait({reader, waiter}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            reader.cancel()
            waiter.cancel()
            outcome, _ = await asyncio.gather(reader, waiter, return_exceptions=True)
        if isinstance(outcome, Exception):
            raise outcome
        if not changed.is_set():
            return
