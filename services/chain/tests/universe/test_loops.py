"""常驻循环的公共写法：出错重来、节奏、名单切换。"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine, Sequence
from typing import Any

import pytest

from chain.universe.loops import every, follow, supervise

from .virtual import run_virtual


async def _run_for(coroutine: Coroutine[Any, Any, None], seconds: float) -> asyncio.Task[None]:
    task = asyncio.create_task(coroutine)
    await asyncio.sleep(seconds)
    return task


async def _stop(task: asyncio.Task[None]) -> None:
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_supervise_restarts_after_errors_and_returns() -> None:
    async def main() -> None:
        seen: list[float] = []

        async def run() -> None:
            seen.append(asyncio.get_running_loop().time())
            if len(seen) == 1:
                raise ValueError("坏了")

        await _stop(await _run_for(supervise("t", run), 12))
        assert seen == [0, 5, 10]

    run_virtual(main())


def test_every_waits_first_and_survives_a_failure() -> None:
    async def main() -> None:
        seen: list[float] = []

        async def step() -> None:
            seen.append(asyncio.get_running_loop().time())
            if len(seen) == 2:
                raise ValueError("坏了")

        await _stop(await _run_for(every(10, step), 35))
        assert seen == [10, 20, 30]

    run_virtual(main())


def test_follow_switches_when_the_list_changes() -> None:
    async def main() -> None:
        names: list[str] = []
        changed = asyncio.Event()
        log: list[str] = []

        async def read(current: Sequence[str]) -> None:
            log.append("+" + ",".join(current))
            try:
                await asyncio.sleep(1_000)
            finally:
                log.append("-" + ",".join(current))

        task = await _run_for(follow(lambda: tuple(names), changed, read), 1)
        assert log == []
        for current in (["a"], ["a", "b"], []):
            names[:] = current
            changed.set()
            await asyncio.sleep(1)
        assert log == ["+a", "-a", "+a,b", "-a,b"]
        await _stop(task)

    run_virtual(main())


def test_follow_hands_errors_and_endings_back() -> None:
    async def main() -> None:
        async def broken(_: Sequence[str]) -> None:
            raise ValueError("订阅被拒")

        async def ended(_: Sequence[str]) -> None: ...

        with pytest.raises(ValueError, match="订阅被拒"):
            await follow(lambda: ("a",), asyncio.Event(), broken)
        await follow(lambda: ("a",), asyncio.Event(), ended)

    run_virtual(main())
