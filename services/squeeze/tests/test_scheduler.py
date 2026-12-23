"""调度：按间隔循环，单轮失败不影响下一轮，可优雅停止。"""

import asyncio

import pytest

from common.clock import SystemClock
from squeeze.scheduler import next_delay_s, run_forever


@pytest.mark.parametrize(
    ("started", "now", "expected"),
    [(0, 0, 600.0), (0, 100_000, 500.0), (0, 600_000, 0.0), (0, 900_000, 0.0)],
)
def test_next_delay_accounts_for_round_duration(started: int, now: int, expected: float) -> None:
    assert next_delay_s(started, now, 600) == expected


async def test_loop_survives_failures_and_stops_on_event() -> None:
    stop = asyncio.Event()
    calls: list[int] = []

    async def job() -> None:
        calls.append(len(calls))
        if len(calls) == 1:
            raise RuntimeError("第一轮炸了")
        if len(calls) == 3:
            stop.set()

    rounds = await asyncio.wait_for(
        run_forever(job, interval_s=0.01, clock=SystemClock(), stop=stop), timeout=5
    )
    assert rounds == 3
    assert calls == [0, 1, 2]


async def test_stop_during_wait_exits_promptly() -> None:
    stop = asyncio.Event()

    async def job() -> None:
        asyncio.get_running_loop().call_later(0.01, stop.set)

    rounds = await asyncio.wait_for(
        run_forever(job, interval_s=3600, clock=SystemClock(), stop=stop), timeout=5
    )
    assert rounds == 1


async def test_already_stopped_runs_nothing() -> None:
    stop = asyncio.Event()
    stop.set()

    async def job() -> None:  # pragma: no cover - 不应被调用
        raise AssertionError

    assert await run_forever(job, interval_s=1, clock=SystemClock(), stop=stop) == 0


def test_next_delay_is_capped_at_one_interval_when_the_wall_clock_jumps_back() -> None:
    """与 market 的 R-6 同源：系统时间回拨 1 小时也最多等一个周期。"""
    assert next_delay_s(3_600_000, 0, 600) == 600
