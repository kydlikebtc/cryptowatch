"""常驻循环的公共写法：出错记日志、隔一会儿重来，只有取消才结束。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from typing import Final

from common.logging import get_logger

__all__ = ["every", "follow", "supervise"]

_log = get_logger(__name__)
_RESTART_S: Final = 5.0
"""循环异常退出后隔多久重来（运行参数，不是业务阈值）。"""

Step = Callable[[], Awaitable[object]]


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
