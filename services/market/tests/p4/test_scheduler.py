"""采集源调度：到期、失败重试、慢源留后台、超时、彼此隔离、收尾。"""

from __future__ import annotations

import asyncio

import pytest

from market.p4.scheduler import SourceScheduler, Timing

from .helpers import MIN, T0, FakeSource

TIMING = Timing(wait_s=0.05, retry_s=60, slack_ms=30_000)


def scheduler(*sources: FakeSource, timing: Timing = TIMING) -> SourceScheduler:
    return SourceScheduler(sources, timing)


async def test_a_source_runs_again_only_after_its_own_interval() -> None:
    fast, slow = FakeSource("fast", 60), FakeSource("slow", 300)
    runner = scheduler(fast, slow)
    for minute in range(6):
        await runner.collect(T0 + minute * MIN)
    assert fast.calls == [T0 + m * MIN for m in range(6)]
    assert slow.calls == [T0, T0 + 5 * MIN]


async def test_scheduling_jitter_does_not_skip_a_whole_cycle() -> None:
    source = FakeSource("s", 300)
    runner = scheduler(source)
    await runner.collect(T0)
    await runner.collect(T0 + 5 * MIN - 20_000)  # 早了 20 秒，半个主周期以内算到期
    assert len(source.calls) == 2


async def test_a_failed_source_is_retried_sooner_and_recovers() -> None:
    source = FakeSource("s", 3_600, error=RuntimeError("上游 502"))
    runner = scheduler(source)
    await runner.collect(T0)
    await runner.collect(T0 + 20_000)  # 还没到重试时间
    assert source.calls == [T0]
    source.error = None
    await runner.collect(T0 + MIN)
    await runner.collect(T0 + 2 * MIN)  # 成功之后回到自己的周期
    assert source.calls == [T0, T0 + MIN]
    assert source.finished == [T0 + MIN]


async def test_retry_is_never_slower_than_the_interval() -> None:
    source = FakeSource("s", 20, error=RuntimeError("坏"))
    runner = scheduler(source, timing=Timing(0.05, 60, 0))
    await runner.collect(T0)
    await runner.collect(T0 + 20_000)
    assert source.calls == [T0, T0 + 20_000]


async def test_one_broken_source_does_not_stop_the_others() -> None:
    bad, good = FakeSource("bad", error=ValueError("坏响应")), FakeSource("good")
    await scheduler(bad, good).collect(T0)
    assert good.finished == [T0]


async def test_a_slow_source_keeps_running_without_blocking_or_doubling() -> None:
    gate = asyncio.Event()
    slow, quick = FakeSource("slow", 60, gate=gate), FakeSource("quick", 60)
    runner = scheduler(slow, quick)
    await asyncio.wait_for(runner.collect(T0), 2)  # 只等 wait_s 就回来
    await runner.collect(T0 + MIN)
    assert slow.calls == [T0]  # 没做完不重复启动
    assert len(quick.calls) == 2
    gate.set()
    await runner.collect(T0 + MIN + 1)
    assert slow.finished == [T0]
    await runner.collect(T0 + 2 * MIN)
    assert slow.calls == [T0, T0 + 2 * MIN]


async def test_a_hung_source_is_cut_off_and_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    source = FakeSource("hung", 60, gate=asyncio.Event())
    real = asyncio.timeout
    monkeypatch.setattr("market.p4.scheduler.asyncio.timeout", lambda _s: real(0.01))
    runner = scheduler(source, timing=Timing(1.0, 60, 0))
    await runner.collect(T0)
    assert source.finished == []
    await runner.collect(T0 + MIN)
    assert source.calls == [T0, T0 + MIN]


async def test_nothing_due_returns_at_once() -> None:
    await scheduler().collect(T0)


def test_health_skips_a_source_that_cannot_report() -> None:
    bad = FakeSource("bad", health_error=RuntimeError("坏"))
    runner = scheduler(bad, FakeSource("good"))
    assert [item.source for item in runner.health()] == ["good"]


async def test_close_cancels_running_work_and_closes_every_source() -> None:
    slow = FakeSource("slow", gate=asyncio.Event())
    bad = FakeSource("bad", close_error=RuntimeError("关不掉"))
    last = FakeSource("last")
    runner = scheduler(slow, bad, last)
    await runner.collect(T0)
    await asyncio.wait_for(runner.aclose(), 2)
    assert (slow.closed, bad.closed, last.closed) == (1, 1, 1)
    assert slow.finished == []


def test_duplicate_names_are_rejected() -> None:
    with pytest.raises(ValueError, match="重名"):
        scheduler(FakeSource("a"), FakeSource("a"))
