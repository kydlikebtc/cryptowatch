"""调度：间隔从上一轮开始算、单轮失败不影响下一轮、stop 置位即退出。"""

from __future__ import annotations

import asyncio

import pytest

from market.runtime.scheduler import next_delay_s, run_forever
from market.runtime.testing import ManualClock


def test_next_delay_counts_from_round_start() -> None:
    assert next_delay_s(10.0, 60) == 50.0
    assert next_delay_s(89.0, 60) == 0.0


def test_next_delay_never_exceeds_one_interval() -> None:
    """R-6：已用时长算出负数（时钟异常）时也最多等一个周期，不会一睡一小时。"""
    assert next_delay_s(-3_600.0, 60) == 60.0


async def test_wall_clock_jumping_back_does_not_stall_the_loop(clock: ManualClock) -> None:
    """R-6：一轮期间系统时间被回拨 1 小时，下一轮仍按单调时钟在一个周期内开始。"""
    stop = asyncio.Event()
    rounds: list[int] = []

    async def job() -> None:
        rounds.append(len(rounds))
        clock.advance(-3_600_000)  # NTP 把墙上时钟往回校
        if len(rounds) == 3:
            stop.set()

    done = await asyncio.wait_for(
        run_forever(job, interval_s=0.01, clock=clock, stop=stop), timeout=2
    )
    assert done == 3


async def test_failing_round_does_not_stop_the_loop(
    clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    stop = asyncio.Event()
    rounds: list[int] = []

    async def job() -> None:
        rounds.append(len(rounds))
        if len(rounds) == 1:
            raise RuntimeError("这一轮坏了")
        if len(rounds) == 3:
            stop.set()

    done = await asyncio.wait_for(
        run_forever(job, interval_s=0.01, clock=clock, stop=stop), timeout=2
    )
    assert done == 3
    assert "round_failed" in caplog.text


async def test_every_round_beats_failed_ones_included(clock: ManualClock) -> None:
    """看门狗看的是「循环还在走」，不是「这一轮成功了没有」：断网时每一轮都失败，不该重启。"""
    stop = asyncio.Event()
    beats: list[int] = []

    async def job() -> None:
        if len(beats) == 2:
            stop.set()
        raise RuntimeError("断网")

    await asyncio.wait_for(
        run_forever(job, interval_s=0.01, clock=clock, stop=stop, beat=lambda: beats.append(1)),
        timeout=2,
    )
    assert len(beats) == 3


async def test_stop_set_before_start_runs_nothing(clock: ManualClock) -> None:
    stop = asyncio.Event()
    stop.set()

    async def job() -> None:
        raise AssertionError("不该执行")

    assert await run_forever(job, interval_s=60, clock=clock, stop=stop) == 0
