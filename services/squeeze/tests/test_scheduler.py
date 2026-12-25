"""调度：按间隔循环，单轮失败不影响下一轮，可优雅停止。"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from common.clock import FixedClock, SystemClock
from squeeze.scheduler import CANCEL_GRACE_S, next_delay_s, run_forever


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


async def test_every_finished_round_beats_failed_ones_included() -> None:
    """看门狗看的是「循环还在走」，不是「这一轮成功了没有」。"""
    stop = asyncio.Event()
    beats: list[int] = []

    async def job() -> None:
        if len(beats) == 2:
            stop.set()
        raise RuntimeError("断网")

    await asyncio.wait_for(
        run_forever(
            job, interval_s=0.01, clock=SystemClock(), stop=stop, beat=lambda: beats.append(1)
        ),
        timeout=5,
    )
    assert len(beats) == 3


@pytest.mark.parametrize(
    ("retry_in_s", "interval_s", "expected"), [(0.01, 3600.0, 0.01), (60.0, 0.02, 0.02)]
)
async def test_round_may_ask_for_an_early_retry_but_never_a_late_one(
    caplog: pytest.LogCaptureFixture, retry_in_s: float, interval_s: float, expected: float
) -> None:
    caplog.set_level(logging.INFO)
    stop = asyncio.Event()
    calls: list[int] = []

    async def job() -> float:
        calls.append(len(calls))
        if len(calls) == 2:
            stop.set()
        return retry_in_s

    rounds = await asyncio.wait_for(
        run_forever(job, interval_s=interval_s, clock=FixedClock(0), stop=stop), timeout=5
    )
    assert rounds == 2
    done = _events(caplog, "round_done")
    assert (done[0]["next_in_s"], done[0]["early_retry"]) == (round(expected, 1), True)


async def test_early_retry_waits_even_when_the_round_slept_past_its_interval() -> None:
    """一轮里睡了几小时，按周期算下一轮早该开始了；连不上时仍要隔一会儿，不能立刻再撞一次。"""
    now = [0]

    class _Clock:
        def now_ms(self) -> int:
            return now[0]

    async def job() -> float:
        now[0] += 8 * 3_600_000
        return 60.0

    stop = asyncio.Event()
    runner = asyncio.create_task(run_forever(job, interval_s=600, clock=_Clock(), stop=stop))
    await asyncio.sleep(0.05)
    stop.set()
    assert await asyncio.wait_for(runner, timeout=5) == 1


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


# ---------------------------------------------------------------- 一轮跑到一半时停机


def _events(caplog: pytest.LogCaptureFixture, name: str) -> list[dict[str, Any]]:
    return [vars(r)["ctx"] for r in caplog.records if r.getMessage() == name]


def _leftovers() -> set[asyncio.Task[Any]]:
    """除了测试自己之外还没结束的任务。"""
    return asyncio.all_tasks() - {asyncio.current_task()}


async def _run(
    job: Callable[[], Awaitable[float | None]],
    stop: asyncio.Event,
    *,
    cancel_grace_s: float = CANCEL_GRACE_S,
    beat: Callable[[], None] = lambda: None,
) -> int:
    """间隔给得很长：能及时返回就说明没有等到下一轮。"""
    return await run_forever(
        job, interval_s=3600, clock=SystemClock(), stop=stop,
        cancel_grace_s=cancel_grace_s, beat=beat,
    )  # fmt: skip


async def test_stop_cancels_the_round_in_flight_and_waits_for_its_cleanup(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    stop, cleaned = asyncio.Event(), []

    async def job() -> None:
        asyncio.get_running_loop().call_later(0.01, stop.set)
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.05)
            cleaned.append(True)

    assert await asyncio.wait_for(_run(job, stop), timeout=5) == 1
    assert cleaned == [True]
    (event,) = _events(caplog, "round_interrupted")
    assert (event["round"], event["reason"], event["outcome"]) == (1, "stop", "cancelled")
    assert 0.04 <= event["cleanup_s"] < 5
    assert _events(caplog, "round_failed") == []
    assert _events(caplog, "round_done") == []  # 被打断的一轮不能记成跑完了
    assert _events(caplog, "scheduler_stopped") == [{"rounds": 1}]
    assert _leftovers() == set()


async def test_round_that_ignores_cancellation_is_abandoned_after_the_limit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    stop, release = asyncio.Event(), asyncio.Event()

    async def job() -> None:
        stop.set()
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                continue

    assert await asyncio.wait_for(_run(job, stop, cancel_grace_s=0.05), timeout=5) == 1
    (event,) = _events(caplog, "round_abandoned")
    assert (event["round"], event["grace_s"]) == (1, 0.05)
    assert _events(caplog, "round_interrupted") == []
    release.set()
    await asyncio.gather(*_leftovers())


async def test_round_that_swallows_cancellation_but_finishes_is_a_clean_stop(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    stop = asyncio.Event()

    async def job() -> None:
        stop.set()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.Event().wait()

    assert await asyncio.wait_for(_run(job, stop), timeout=5) == 1
    (event,) = _events(caplog, "round_interrupted")
    assert event["outcome"] == "finished"


async def test_round_finishing_together_with_stop_counts_as_done(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    stop = asyncio.Event()

    async def job() -> None:
        await asyncio.sleep(0)
        stop.set()

    assert await asyncio.wait_for(_run(job, stop), timeout=5) == 1
    assert _events(caplog, "round_interrupted") == []
    assert len(_events(caplog, "round_done")) == 1


@pytest.mark.parametrize("while_cancelling", [False, True])
async def test_failure_together_with_stop_is_logged_and_still_stops_cleanly(
    caplog: pytest.LogCaptureFixture, while_cancelling: bool
) -> None:
    caplog.set_level(logging.INFO)
    stop = asyncio.Event()

    async def job() -> None:
        stop.set()
        try:
            if while_cancelling:
                await asyncio.Event().wait()
        finally:
            raise RuntimeError("和停机撞在一起")

    assert await asyncio.wait_for(_run(job, stop), timeout=5) == 1
    (failed,) = [r for r in caplog.records if r.getMessage() == "round_failed"]
    assert failed.exc_info
    assert isinstance(failed.exc_info[1], RuntimeError)
    assert [e["outcome"] for e in _events(caplog, "round_interrupted")] == (
        ["failed"] if while_cancelling else []
    )


async def test_outer_cancellation_propagates_and_takes_the_round_with_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    started, cleaned = asyncio.Event(), []

    async def job() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.01)
            cleaned.append(True)

    runner = asyncio.create_task(_run(job, asyncio.Event()))
    await started.wait()
    runner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(runner, timeout=5)
    assert cleaned == [True]
    assert _leftovers() == set()
    assert [e["reason"] for e in _events(caplog, "round_interrupted")] == ["cancelled"]


async def test_outer_cancellation_during_the_cleanup_is_not_swallowed() -> None:
    stop, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def job() -> None:
        stop.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaning.set()
            await release.wait()

    runner = asyncio.create_task(_run(job, stop))
    await cleaning.wait()
    runner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(runner, timeout=5)
    release.set()
    await asyncio.gather(*_leftovers(), return_exceptions=True)


async def test_round_cancelling_itself_is_just_a_failed_round(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """里层冒出来的取消不是停机信号：不能把整个服务带走。"""
    caplog.set_level(logging.INFO)
    stop = asyncio.Event()
    calls: list[int] = []

    async def job() -> None:
        calls.append(len(calls))
        if len(calls) == 1:
            raise asyncio.CancelledError
        stop.set()

    rounds = await asyncio.wait_for(
        run_forever(job, interval_s=0.01, clock=SystemClock(), stop=stop), timeout=5
    )
    assert rounds == 2
    assert [e["round"] for e in _events(caplog, "round_failed")] == [1]


def test_cleanup_limit_leaves_room_within_the_container_grace_period() -> None:
    """compose 给 20 秒；收尾之后还要关客户端、关库，至少留出三分之一。"""
    assert 0 < CANCEL_GRACE_S <= 20 * 2 / 3
