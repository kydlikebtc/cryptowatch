"""清理与折叠长期没做成要有人知道，又不许把「刚睡醒」当成没做成。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

import pytest

from chain.domain import SourceHealth
from chain.errors import StorageError
from chain.runtime import prune_watch
from chain.runtime.maintenance import Maintenance
from chain.runtime.prune_watch import PRUNE_OK_KEY, SRC_PRUNE, PruneWatch
from chain.runtime.scheduler import run_by_clock
from chain.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS, S_MS
from chain.testing import NOW_MS, ManualClock, MemoryChainStore

from .harness import RULES, FakePublisher, clock_at, make_app
from .test_clock_jobs import EVERY_S, FIRST_S, FakeLog, Timeline, _DoneError

GRACE_MIN = 40
"""到点后要给的机会：首次的半小时，加上留给它跑完的十分钟。"""


@pytest.fixture
def log(monkeypatch: pytest.MonkeyPatch) -> FakeLog:
    fake = FakeLog()
    monkeypatch.setattr(prune_watch, "_log", fake)
    return fake


@dataclass
class Rig:
    """墙钟与「醒着的秒数」分开走；每分钟问一次健康，像快车道那样。"""

    store: MemoryChainStore = field(default_factory=MemoryChainStore)
    clock: ManualClock = field(default_factory=lambda: ManualClock(NOW_MS))
    awake_s: float = 0.0
    watch: PruneWatch = field(init=False)

    def __post_init__(self) -> None:
        self.restart()

    def restart(self) -> None:
        self.watch = PruneWatch(
            self.store, self.clock, interval_s=EVERY_S, first_s=FIRST_S,
            monotonic=lambda: self.awake_s,
        )  # fmt: skip

    def awake(self, minutes: int) -> int | None:
        """醒着过这么多分钟；返回第几分钟第一次报异常，一直没报为 None。"""
        first: int | None = None
        for minute in range(1, minutes + 1):
            self.clock.ms += MINUTE_MS
            self.awake_s += 60
            if self.watch.health() and first is None:
                first = minute
        return first

    def asleep(self, hours: float) -> None:
        self.clock.ms += round(hours * HOUR_MS)

    def pruned(self) -> None:
        self.watch.succeeded(self.clock.now_ms())


# ---------------------------------------------------------------- 起点
def test_the_first_start_counts_from_now() -> None:
    rig = Rig()
    rig.watch.begin()
    assert rig.store.get_meta(PRUNE_OK_KEY) == str(NOW_MS)


def test_a_restart_goes_on_counting() -> None:
    rig = Rig()
    rig.store.set_meta(PRUNE_OK_KEY, str(NOW_MS - 11 * HOUR_MS))
    rig.watch.begin()
    assert rig.store.get_meta(PRUNE_OK_KEY) == str(NOW_MS - 11 * HOUR_MS)
    assert rig.awake(59) is None
    assert rig.awake(5) == 2, "满 12 小时还不算，超过才算"


@pytest.mark.parametrize("stored", [str(NOW_MS + DAY_MS), "不是数字"])
def test_a_useless_mark_counts_as_now(stored: str) -> None:
    rig = Rig()
    rig.store.set_meta(PRUNE_OK_KEY, stored)
    rig.watch.begin()
    assert rig.store.get_meta(PRUNE_OK_KEY) == str(NOW_MS)


def test_an_unreadable_mark_does_not_stop_the_service(log: FakeLog) -> None:
    class Broken(MemoryChainStore):
        def get_meta(self, key: str) -> str | None:
            raise StorageError("读不出来")

    rig = Rig(store=Broken())
    rig.watch.begin()
    assert (log.rows[0]["level"], log.rows[0]["event"]) == ("warning", "prune_mark_unavailable")
    assert rig.awake(12 * 60 + 5) == 12 * 60 + 1


# ---------------------------------------------------------------- 超期
def test_nothing_is_reported_without_a_start() -> None:
    """`once` 不清理，也就不调 `begin`。"""
    assert Rig().awake(3 * 24 * 60) is None


def test_two_missed_rounds_are_reported_once(log: FakeLog) -> None:
    rig = Rig()
    rig.watch.begin()
    assert rig.awake(20 * 60) == 12 * 60 + 1
    (entry,) = rig.watch.health()
    assert (entry.source, entry.ok, entry.last_ok_ms) == (SRC_PRUNE, False, NOW_MS)
    assert entry.error is not None
    assert len(entry.error) <= 80, "中继只转述前 80 个字"
    (row,) = [row for row in log.rows if row["level"] == "error"]
    assert row["event"] == "prune_overdue"
    assert (row["last_ok_ms"], row["age_h"], row["limit_h"]) == (NOW_MS, 12.0, 12.0)


def test_a_success_clears_it_and_the_next_lapse_is_logged_again(log: FakeLog) -> None:
    rig = Rig()
    rig.watch.begin()
    rig.awake(13 * 60)
    rig.pruned()
    assert rig.awake(12 * 60) is None
    assert rig.awake(1) == 1
    assert [row["level"] for row in log.rows].count("error") == 2


# ---------------------------------------------------------------- 睡眠与时钟
def test_waking_up_gives_the_job_a_chance_first() -> None:
    rig = Rig()
    rig.watch.begin()
    rig.awake(5 * 60)
    rig.asleep(10)
    assert rig.awake(GRACE_MIN + 5) == GRACE_MIN + 1


def test_short_naps_do_not_restart_the_grace() -> None:
    """合盖后短暂唤醒几次：每次都从头给宽限的话，清理一直失败也永远报不出来。"""
    rig = Rig()
    rig.watch.begin()
    for _ in range(4):
        rig.asleep(6)
        assert rig.awake(10) is None
    rig.asleep(6)
    assert rig.awake(10) is not None


@pytest.mark.parametrize("minutes", [60, 0])
def test_each_round_gets_its_own_grace(minutes: int) -> None:
    """上一轮隔了一小时才做成，宽限早用完了；做成之后过多久睡过去，醒来都从头给。"""
    rig = Rig()
    rig.watch.begin()
    rig.asleep(7)
    assert rig.awake(60) is None
    rig.pruned()
    assert rig.awake(minutes) is None
    rig.asleep(13)
    assert rig.awake(GRACE_MIN + 5) == GRACE_MIN + 1


def test_failing_since_before_the_sleep_is_not_forgiven() -> None:
    """睡前醒着的一个小时里已经到点、又没做成：机会给过了，醒来不用再等。"""
    rig = Rig()
    rig.watch.begin()
    assert rig.awake(7 * 60) is None
    rig.asleep(8)
    assert rig.awake(1) == 1


def test_a_long_stop_gives_the_first_run_a_chance() -> None:
    rig = Rig()
    rig.watch.begin()
    rig.asleep(72)
    rig.restart()
    rig.watch.begin()
    assert rig.awake(GRACE_MIN + 5) == GRACE_MIN + 1


def test_a_clock_ahead_for_a_moment_reports_nothing() -> None:
    rig = Rig()
    rig.watch.begin()
    rig.clock.ms += 40 * DAY_MS
    assert rig.awake(30) is None
    rig.clock.ms -= 40 * DAY_MS
    assert rig.awake(11 * 60) is None


def test_a_clock_ahead_for_a_moment_does_not_use_up_the_grace() -> None:
    """时钟快着的那几分钟看着像到点了，校正后不算数；之后睡过去，醒来照样从头给宽限。"""
    rig = Rig()
    rig.watch.begin()
    rig.clock.ms += 40 * DAY_MS
    assert rig.awake(5) is None
    rig.clock.ms -= 40 * DAY_MS
    assert rig.awake(60) is None
    rig.asleep(13)
    assert rig.awake(GRACE_MIN + 5) == GRACE_MIN + 1


def test_a_clock_set_back_counts_from_then() -> None:
    """时钟快着的时候记下的成功时刻，校正后比现在还晚：不能等真实时间追上才开始数。"""
    rig = Rig()
    rig.watch.begin()
    rig.clock.ms += 2 * DAY_MS
    rig.pruned()
    rig.clock.ms -= 2 * DAY_MS
    assert rig.awake(13 * 60) == 12 * 60 + 2


@pytest.mark.parametrize("hours", [9, 60])
async def test_overnight_and_weekend_sleep_stay_quiet(hours: int) -> None:
    """和真的 `run_by_clock` 一起走：睡一夜醒来就补，睡过周末晚半小时补，都来得及。"""
    line, store = Timeline(naps=20 * 60, jumps={300: hours * HOUR_MS}), MemoryChainStore()
    watch = PruneWatch(
        store, line.clock, interval_s=EVERY_S, first_s=FIRST_S, monotonic=lambda: line.awake_s
    )
    watch.begin()
    maintenance = Maintenance(store, RULES, None, line.clock, 220, watch)
    seen: list[SourceHealth] = []

    async def nap(seconds: float) -> None:
        await line.sleep(seconds)
        seen.extend(watch.health())

    with pytest.raises(_DoneError):
        await run_by_clock(
            maintenance.prune, name="prune", clock=line.clock, interval_s=EVERY_S,
            first_s=FIRST_S, sleep=nap,
        )  # fmt: skip
    assert seen == []
    assert int(store.get_meta(PRUNE_OK_KEY) or 0) > NOW_MS + hours * HOUR_MS


# ---------------------------------------------------------------- 接线
async def test_a_successful_prune_leaves_its_time() -> None:
    clock, store = clock_at(), MemoryChainStore()
    await Maintenance(store, RULES, None, clock, 220).prune()
    assert store.get_meta(PRUNE_OK_KEY) == str(NOW_MS)


async def test_a_failed_prune_leaves_nothing() -> None:
    class Broken(MemoryChainStore):
        def prune(self, cutoffs: Mapping[str, int]) -> Mapping[str, int]:
            raise StorageError("库写不进")

    store = Broken()
    with pytest.raises(StorageError):
        await Maintenance(store, RULES, None, clock_at(), 220).prune()
    assert store.get_meta(PRUNE_OK_KEY) is None


async def test_an_overdue_prune_reaches_the_block_but_not_the_sentinels() -> None:
    clock, store, publisher = clock_at(), MemoryChainStore(), FakePublisher()
    app = make_app(clock, store, publisher)
    watch = app.maintenance.watch
    assert watch is not None
    assert (watch._interval_ms, watch._chance_s) == (6 * HOUR_MS, GRACE_MIN * 60), "和清理同一套"
    awake_s = 0.0
    watch._monotonic = lambda: awake_s
    await app.maintenance.begin()
    await app.service.fast_round()
    clock.ms += 13 * HOUR_MS
    for awake_s in (0.0, (GRACE_MIN + 1) * 60.0):  # noqa: B007 由上面的 lambda 读
        clock.ms += MINUTE_MS
        await app.service.fast_round()
    health = publisher.last("hl_positions").payload.data_health
    assert [(h.ok, h.last_ok_ms) for h in health if h.source == SRC_PRUNE] == [(False, NOW_MS)]
    events = store.sentinel_events(0, 2**62)
    assert not [event for event in events if SRC_PRUNE in str(event)]

    await app.maintenance.prune()
    clock.ms += 60 * S_MS
    await app.service.fast_round()
    health = publisher.last("hl_positions").payload.data_health
    assert SRC_PRUNE not in {h.source for h in health}
