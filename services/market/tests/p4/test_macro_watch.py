"""宏观事件的记忆：块里只列未来的，刚公布的由它记着；改期、重启、日历暂时取不到都不出错。"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from contract import samples
from contract.macro import MacroBlock, MacroEvent
from market.p4.api import CycleCtx, JobResult, P4Deps
from market.p4.hooks import P4Runtime
from market.p4.link import P4Link
from market.p4.macro_watch import WATCH_KEY, MacroWatch
from market.p4.scheduler import SourceScheduler, Timing
from market.p4.storage import P4Store
from market.storage import StorageError

from ..sentinel.macro_factories import macro_event
from .helpers import DAY, HOUR, MIN, T0, FakeJob

RELEASE = T0 + 13 * HOUR + 30 * MIN
CPI = macro_event("cpi", RELEASE, id="cpi-day1")
FOMC = macro_event("fomc", RELEASE + 9 * DAY, id="fomc-day10")
NEXT = macro_event("cpi", RELEASE + 30 * DAY, id="cpi-day31")


def block(*events: MacroEvent) -> MacroBlock:
    return samples.build_macro_block().model_copy(update={"events": events})


def ids(watch: MacroWatch) -> list[str]:
    return [event.id for event in watch.events or ()]


def test_nothing_is_known_before_the_first_block(store: P4Store) -> None:
    watch = MacroWatch(store)
    assert watch.events is None
    watch.note(None, T0)  # 不到宏观块的周期
    watch.note(samples.build_range_block(), T0)
    watch.note(block(), T0)  # 有块但日历不可用
    assert watch.events is None


def test_a_released_event_is_remembered_after_it_leaves_the_calendar(store: P4Store) -> None:
    watch = MacroWatch(store)
    watch.note(block(CPI, FOMC), RELEASE - HOUR)
    watch.note(block(FOMC, NEXT), RELEASE + MIN)  # 新块里只有未来的
    assert ids(watch) == ["cpi-day1", "fomc-day10", "cpi-day31"]
    watch.note(block(FOMC, NEXT), RELEASE + DAY)
    assert ids(watch) == ["cpi-day1", "fomc-day10", "cpi-day31"]
    watch.note(block(FOMC, NEXT), RELEASE + DAY + 1)  # 满一天就忘掉
    assert ids(watch) == ["fomc-day10", "cpi-day31"]


def test_a_block_made_in_the_very_moment_of_the_release_does_not_lose_it(store: P4Store) -> None:
    """日历只收严格晚于「现在」的事件，所以恰好到点的那一份里就已经没有它了。"""
    watch = MacroWatch(store)
    watch.note(block(CPI, FOMC), RELEASE - HOUR)
    watch.note(block(FOMC), RELEASE)
    assert ids(watch) == ["cpi-day1", "fomc-day10"]


def test_moved_and_cancelled_events_are_logged_as_warnings(
    store: P4Store, caplog: pytest.LogCaptureFixture
) -> None:
    watch = MacroWatch(store)
    later = CPI.model_copy(update={"ts_ms": RELEASE + 90 * MIN})
    with caplog.at_level(logging.INFO, logger="market.p4.macro_watch"):
        watch.note(block(CPI, FOMC), RELEASE - 2 * HOUR)
        watch.note(block(later, FOMC), RELEASE - HOUR)  # 改期
        watch.note(block(FOMC, NEXT), RELEASE)  # 取消
        watch.note(block(NEXT), RELEASE + 10 * DAY + 1)  # 声明已过、满一天忘掉：不是取消
    said = [r for r in caplog.records if r.getMessage() == "macro_watch_updated"]
    assert [r.levelname for r in said] == ["INFO", "WARNING", "WARNING", "INFO"]
    assert said[1].ctx["moved"] == {"cpi-day1": (RELEASE, later.ts_ms)}  # type: ignore[attr-defined]
    assert said[2].ctx["gone"] == ["cpi-day1"]  # type: ignore[attr-defined]


def test_a_moved_event_replaces_the_old_time(store: P4Store) -> None:
    watch = MacroWatch(store)
    watch.note(block(CPI, FOMC), RELEASE - HOUR)
    later = CPI.model_copy(update={"ts_ms": RELEASE + 90 * MIN})
    watch.note(block(later, FOMC), RELEASE - 40 * MIN)
    assert [e.ts_ms for e in watch.events or ()] == [later.ts_ms, FOMC.ts_ms]


def test_a_postponement_learned_after_the_old_time_drops_the_old_one(store: P4Store) -> None:
    """旧时刻已经过去才知道改到了当天晚些时候：那次「公布」并没有发生，不能再给反应总结。"""
    watch = MacroWatch(store)
    watch.note(block(CPI), RELEASE - HOUR)
    later = CPI.model_copy(update={"ts_ms": RELEASE + 90 * MIN})
    watch.note(block(later), RELEASE + 10 * MIN)
    assert [e.ts_ms for e in watch.events or ()] == [later.ts_ms]


def test_a_future_event_that_left_the_calendar_is_dropped(store: P4Store) -> None:
    watch = MacroWatch(store)
    watch.note(block(CPI, FOMC), RELEASE - 2 * HOUR)
    watch.note(block(FOMC), RELEASE - HOUR)
    assert ids(watch) == ["fomc-day10"]


def test_an_unavailable_calendar_does_not_erase_what_is_known(store: P4Store) -> None:
    watch = MacroWatch(store)
    watch.note(block(CPI, FOMC), RELEASE - HOUR)
    watch.note(block(), RELEASE - MIN)
    assert ids(watch) == ["cpi-day1", "fomc-day10"]


def test_the_certainty_is_updated_with_the_schedule(store: P4Store) -> None:
    watch = MacroWatch(store)
    watch.note(block(macro_event("cpi", RELEASE, id="x", verified=False)), RELEASE - 2 * HOUR)
    watch.note(block(macro_event("cpi", RELEASE, id="x")), RELEASE - HOUR)
    (event,) = watch.events or ()
    assert event.verified


def test_a_restart_right_after_the_release_still_knows_it(store: P4Store) -> None:
    MacroWatch(store).note(block(CPI, FOMC), RELEASE - HOUR)
    restarted = MacroWatch(store)
    assert ids(restarted) == ["cpi-day1", "fomc-day10"]  # 第一轮就有，不必等宏观块
    restarted.note(block(FOMC), RELEASE + 3 * MIN)
    assert ids(restarted) == ["cpi-day1", "fomc-day10"]


def test_it_writes_only_when_something_changed(
    store: P4Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch = MacroWatch(store)
    writes: list[str] = []
    real = store.kv_set

    def counted(key: str, value: str, now_ms: int) -> None:
        writes.append(key)
        real(key, value, now_ms)

    monkeypatch.setattr(store, "kv_set", counted)
    for minute in range(3):
        watch.note(block(CPI, FOMC), RELEASE - HOUR + minute * MIN)
    assert writes == [WATCH_KEY]
    MacroWatch(store).note(block(CPI, FOMC), RELEASE - HOUR + 3 * MIN)  # 重启后内容没变：不重写
    assert writes == [WATCH_KEY]


def test_storage_trouble_never_leaks(store: P4Store, monkeypatch: pytest.MonkeyPatch) -> None:
    def locked(*_: object) -> Any:
        raise StorageError("库被锁住了")

    watch = MacroWatch(store)
    with monkeypatch.context() as patch:
        patch.setattr(store, "kv_set", locked)
        watch.note(block(CPI), RELEASE - HOUR)
    assert ids(watch) == ["cpi-day1"]  # 没写进库，内存里照样有
    assert store.kv_get(WATCH_KEY) is None
    watch.note(block(CPI), RELEASE - HOUR + MIN)  # 下一次补写
    assert store.kv_get(WATCH_KEY) is not None
    with monkeypatch.context() as patch:
        patch.setattr(store, "kv_get", locked)
        assert MacroWatch(store).events is None
    store.kv_set(WATCH_KEY, "{坏的", T0)
    assert MacroWatch(store).events is None


# ---------------------------------------------------------------- 接进 P4 运行时
def runtime(watch: MacroWatch | None, *jobs: Any) -> P4Runtime:
    deps: Any = P4Deps(None, None, None, None, None)  # type: ignore[arg-type]
    return P4Runtime(
        scheduler=SourceScheduler((), Timing(0.05, 60, 0)), feeds=(), jobs=jobs,
        make_deps=lambda now_ms: deps, macro_watch=watch,
    )  # fmt: skip


async def test_the_runtime_notes_the_patched_block_not_the_original(store: P4Store) -> None:
    job = FakeJob("macro", JobResult(patched={"macro": block(CPI)}))
    p4 = P4Link(runtime(MacroWatch(store), job))
    assert p4.macro_events() is None
    await p4.augment(RELEASE - HOUR, {"macro": block()}, None)
    assert [e.id for e in p4.macro_events() or ()] == ["cpi-day1"]
    await p4.augment(RELEASE - HOUR + MIN, {}, None)  # 没到宏观块的周期：记忆还在
    assert [e.id for e in p4.macro_events() or ()] == ["cpi-day1"]


async def test_a_failed_macro_job_keeps_the_events_and_says_so(
    store: P4Store, caplog: pytest.LogCaptureFixture
) -> None:
    """宏观任务没出补丁时，本轮的块是不带日程的原块：留着已知的，并且要能从日志里看出来。"""
    watch = MacroWatch(store)
    watch.note(block(CPI), RELEASE - HOUR)
    p4 = P4Link(runtime(watch, FakeJob("macro", JobResult())))
    with caplog.at_level(logging.WARNING, logger="market.p4.macro_watch"):
        await p4.augment(RELEASE - MIN, {"macro": block()}, None)
    assert [e.id for e in p4.macro_events() or ()] == ["cpi-day1"]
    warned = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert [r.getMessage() for r in warned] == ["macro_watch_no_schedule"]


async def test_without_p4_or_a_watch_there_are_no_events(store: P4Store) -> None:
    assert P4Link().macro_events() is None
    assert P4Link(runtime(None)).macro_events() is None


def test_a_broken_watch_only_loses_itself(store: P4Store, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_: object) -> None:
        raise RuntimeError("坏了")

    watch = MacroWatch(store)
    monkeypatch.setattr(MacroWatch, "note", boom)
    score = JobResult(extra={"score": samples.build_score_block()})
    out = runtime(watch, FakeJob("scorer", score)).on_cycle(CycleCtx(T0, {"macro": block(CPI)}))
    assert out.failed == ("macro_watch",)
    assert set(out.extra) == {"score"}
