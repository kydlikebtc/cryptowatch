"""常驻循环的公共写法：出错重来、节奏、名单切换。"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine, Sequence
from typing import Any

import pytest

from chain.universe.loops import (
    ClockReading,
    Due,
    due_at,
    every,
    follow,
    read_clocks,
    slept_ms,
    supervise,
)

from .virtual import LoopClock, run_virtual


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


# ---------------------------------------------------------------- 按墙钟判断到没到点

HOUR_MS = 3_600_000


@pytest.mark.parametrize(
    ("now_ms", "since_ms", "slept", "expected"),
    [
        (HOUR_MS, None, False, Due("first", 0)),
        (HOUR_MS - 1, 0, False, None),
        (HOUR_MS - 1, 0, True, None),
        (HOUR_MS, 0, False, Due("on_time", 0)),
        # 晚了很多却没睡过（上一次做得太久）：不能说成睡过头。
        (3 * HOUR_MS, 0, False, Due("on_time", 2 * HOUR_MS)),
        (3 * HOUR_MS, 0, True, Due("overslept", 2 * HOUR_MS)),
        # 墙钟被往回拨：等它自己走回来可能要很久，按到点算。
        (HOUR_MS - 1, HOUR_MS, False, Due("clock_back", 0)),
        (HOUR_MS, HOUR_MS, False, None),
    ],
)
def test_due_at_reads_the_wall_clock(
    now_ms: int, since_ms: int | None, slept: bool, expected: Due | None
) -> None:
    assert due_at(now_ms, since_ms, wait_ms=HOUR_MS, slept=slept) == expected


@pytest.mark.parametrize(
    ("wall_ms", "loop_ms", "expected"),
    [
        (30_000, 30_000, 0),
        # 循环被堵住或上一次做得太久：两个钟一起走，不算睡过。
        (900_000, 900_000, 0),
        # 差这么一点是校时。
        (40_000, 30_000, 0),
        (40_001, 30_000, 10_001),
        # 2026-12-25 的短暂唤醒里最短的一段睡眠。
        (71_500, 30_000, 41_500),
        # 墙钟被往回拨。
        (-HOUR_MS, 30_000, 0),
    ],
)
def test_sleep_is_the_wall_clock_running_ahead(wall_ms: int, loop_ms: int, expected: int) -> None:
    before = ClockReading(HOUR_MS, 5_000)
    now = ClockReading(HOUR_MS + wall_ms, 5_000 + loop_ms)
    assert slept_ms(before, now) == expected
    assert slept_ms(None, now) == 0


def test_read_clocks_reads_both_at_once() -> None:
    async def main() -> None:
        clock = LoopClock()
        before = read_clocks(clock)
        await asyncio.sleep(30)
        clock.shift_ms = HOUR_MS
        now = read_clocks(clock)
        assert now == ClockReading(before.wall_ms + 30_000 + HOUR_MS, before.loop_ms + 30_000)
        assert slept_ms(before, now) == HOUR_MS

    run_virtual(main())
