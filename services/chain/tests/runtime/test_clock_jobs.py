"""隔几小时才做一次的后台活（清理与折叠）：按墙上时钟到点，不怕反复重启与休眠。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import pytest

from chain.runtime import scheduler, serve
from chain.runtime.scheduler import run_by_clock
from chain.runtime.tuning import DAY_MS, HOUR_MS, S_MS, Tuning
from chain.testing import NOW_MS, ManualClock, MemoryChainStore

from .harness import FakePublisher, clock_at, make_app

MINUTE_MS = 60 * S_MS
FIRST_S, EVERY_S = 1_800.0, 21_600.0


class _DoneError(Exception):
    """时间线走完了。"""


@dataclass
class FakeLog:
    """替掉模块里的日志器，按先后记下每一条。"""

    rows: list[dict[str, Any]] = field(default_factory=list)

    def info(self, event: str, **fields: Any) -> None:
        self.rows.append({"level": "info", "event": event, **fields})

    def warning(self, event: str, **fields: Any) -> None:
        self.rows.append({"level": "warning", "event": event, **fields})

    def error(self, event: str, **fields: Any) -> None:
        self.rows.append({"level": "error", "event": event, **fields})


@dataclass
class Timeline:
    """假的 `sleep`：每睡一次时钟照走；`jumps` 里第几次醒来时另外跳一段（主机休眠、校时）。

    `awake_s` 只数睡的那些秒，不含跳过去的，相当于休眠时不走的单调时钟。
    """

    naps: int
    jumps: Mapping[int, int] = field(default_factory=dict)
    clock: ManualClock = field(default_factory=lambda: ManualClock(NOW_MS))
    ran: list[int] = field(default_factory=list)
    awake_s: float = 0.0
    _n: int = 0

    async def sleep(self, seconds: float) -> None:
        if self._n == self.naps:
            raise _DoneError
        self._n += 1
        self.awake_s += seconds
        self.clock.ms += round(seconds * S_MS) + self.jumps.get(self._n, 0)
        await asyncio.sleep(0)

    async def job(self) -> None:
        """记下是第几分钟做的。"""
        self.ran.append((self.clock.now_ms() - NOW_MS) // MINUTE_MS)

    async def run(self, job: Callable[[], Awaitable[object]] | None = None) -> list[int]:
        with pytest.raises(_DoneError):
            await run_by_clock(
                job or self.job, name="t", clock=self.clock, interval_s=EVERY_S, first_s=FIRST_S,
                sleep=self.sleep,
            )  # fmt: skip
        return self.ran


async def test_the_first_time_does_not_wait_a_whole_interval() -> None:
    assert await Timeline(naps=13 * 60).run() == [30, 390, 750]


async def test_time_spent_asleep_counts() -> None:
    """第 100 分钟合盖 5 小时：按醒着的时间数要到第 690 分钟，按墙钟醒来后第一次看就到点了。"""
    ran = await Timeline(naps=200, jumps={100: 5 * HOUR_MS}).run()
    assert ran == [30, 400]


async def test_a_clock_set_back_does_not_push_it_out_of_reach() -> None:
    """第一次之前时钟快了两天又校正回来：快的那一会儿不做，校正后最多再等一个 `first_s`。"""
    ran = await Timeline(naps=400, jumps={10: 48 * HOUR_MS, 20: -48 * HOUR_MS}).run()
    assert ran == [20 + 30]


async def test_a_clock_set_back_later_waits_at_most_one_interval() -> None:
    """做过一次之后往回拨两天：从拨回的那一刻起最多再等一个间隔。"""
    ran = await Timeline(naps=500, jumps={100: -48 * HOUR_MS}).run()
    assert ran == [30, 100 - 48 * 60 + 360]


async def test_a_clock_far_ahead_for_a_moment_prunes_nothing() -> None:
    """时钟快 40 天、两分钟后校正：按错的时刻清理会把明细全删掉，所以那一会儿不许做。"""
    ran = await Timeline(naps=450, jumps={40: 40 * DAY_MS, 42: -40 * DAY_MS}).run()
    assert ran == [30, 42 + 360]


async def test_sleeping_over_a_day_only_costs_half_an_hour() -> None:
    """分不清是真睡了一天多、还是时钟突然快了：真睡了的话，醒来再等半小时就做。"""
    ran = await Timeline(naps=200, jumps={100: 30 * HOUR_MS}).run()
    assert ran == [30, 30 * 60 + 100 + 30]


async def test_a_jump_of_exactly_a_day_is_not_postponed() -> None:
    """界是「超过一天」；一天之内的照常补做。"""
    ran = await Timeline(naps=101, jumps={100: DAY_MS - MINUTE_MS}).run()
    assert ran == [30, 24 * 60 + 99]


async def test_a_failing_job_raises_through() -> None:
    """失败要传给看护它的 `keep_running` 去记日志、重来；吞掉就成了没做成又没人知道。"""

    async def broken() -> None:
        raise RuntimeError("库写不进")

    line = Timeline(naps=400)
    with pytest.raises(RuntimeError, match="库写不进"):
        await run_by_clock(
            broken, name="t", clock=line.clock, interval_s=EVERY_S, first_s=FIRST_S,
            sleep=line.sleep,
        )  # fmt: skip
    assert line.clock.now_ms() == NOW_MS + 30 * MINUTE_MS, "第一次到点就抛出，没有接着数"


async def test_a_slow_job_is_counted_from_its_end() -> None:
    line = Timeline(naps=400)

    async def slow() -> None:
        await line.job()
        line.clock.ms += 20 * MINUTE_MS

    assert await line.run(slow) == [30, 410]


async def test_it_logs_how_late_it_was(monkeypatch: pytest.MonkeyPatch) -> None:
    """日志要说得清为什么这时候做：第一次还是到点，晚了多少。"""
    log = FakeLog()
    monkeypatch.setattr(scheduler, "_log", log)
    await Timeline(naps=200, jumps={100: 5 * HOUR_MS}).run()
    assert [(row["event"], row["job"], row["first"], row["late_s"]) for row in log.rows] == [
        ("clock_job_due", "t", True, 0),
        ("clock_job_due", "t", False, 600),
    ]


async def test_it_logs_why_it_was_postponed(monkeypatch: pytest.MonkeyPatch) -> None:
    log = FakeLog()
    monkeypatch.setattr(scheduler, "_log", log)
    await Timeline(naps=50, jumps={40: 40 * DAY_MS}).run()
    _, postponed = log.rows
    assert postponed == {
        "level": "warning", "event": "clock_job_postponed", "job": "t", "first": False,
        "leapt_s": 40 * 86_400 + 60, "late_s": 40 * 86_400 - 350 * 60, "retry_s": FIRST_S,
        "now_ms": NOW_MS + 40 * DAY_MS + 40 * MINUTE_MS,
    }  # fmt: skip


async def test_pruning_starts_soon_after_a_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    """接线：清理走的是按墙钟到点的这一种，首次间隔取自 `prune_first_s`。"""
    asked: dict[str, Any] = {}

    async def capture(job: Any, **options: Any) -> None:
        asked.update(options, job=job)

    monkeypatch.setattr(serve, "run_by_clock", capture)
    app = make_app(clock_at(), MemoryChainStore(), FakePublisher())
    await asyncio.wait_for(asyncio.ensure_future(dict(serve._background(app))["prune"]()), 5)
    tuning = Tuning()
    assert asked["job"] == app.maintenance.prune
    assert asked["name"] == "prune"
    assert asked["clock"] is app.clock
    assert (asked["first_s"], asked["interval_s"]) == (1_800.0, 21_600.0)
    assert (tuning.prune_first_s, tuning.prune_interval_s) == (1_800.0, 21_600.0)
