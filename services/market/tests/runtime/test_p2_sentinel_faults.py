"""哨兵那一部分出故障时不丢边沿事件（评审 S-04）。

- 哨兵轮失败（读近期事件 / 写库抛错）：本轮快照**不**当作「上一轮」，下一轮拿故障前的快照重新
  比较，边沿规则照常补报；
- 写到一半失败：已经落库的那几条照样作为本轮新事件交出去（否则它们只进页面、永远不进推送）。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from contract import SentinelEvent, sentinel_event_id
from market.rules.structure_model import StructureRules
from market.runtime.p2.events import EventWriteError, MemoryEventLog, StoreEventLog
from market.runtime.p2.history import History, HistoryParams, load_history
from market.runtime.p2.runner import PART_SENTINELS, Runner, step_times
from market.runtime.p2.snapshot import NO_EXTRAS
from market.runtime.p2.states import init_states
from market.sentinel.types import EngineCfg
from market.storage import StorageError
from market.storage.repo import MarketRepo

from .p2_fakes import HOUR, MIN, T0, FakeCalcs, seed_bars

MINUTES = 2 * 1440
END = T0 + MINUTES * MIN
STEP = 15 * MIN


# 每根 4H 的最后一小时都放量：4H 收盘那一轮既可能确认拐点、又一定有背离，一轮不止一条事件
LAST_HOURS = [m for m in range(MINUTES) if (m // 60) % 4 == 3]


def history(repo: MarketRepo, rules: StructureRules, spike: Sequence[int] = ()) -> History:
    seed_bars(repo, MINUTES, spike_at=spike)
    params = HistoryParams(end_ms=END + 1, price_fresh_ms=5 * MIN, dvol_stale_ms=HOUR)
    return load_history(repo, rules, "BTC", params)


def event(key: str, ts_ms: int) -> SentinelEvent:
    return SentinelEvent(
        id=sentinel_event_id(key, ts_ms), ts_ms=ts_ms, cat="structure", rule_id="box_breakout",
        rule_version="v", dir=1, severity="warn", price=97_000.0, title="标题", lines=("一行",),
        context=None, kv=(), dedup_key=key,
    )  # fmt: skip


class FlakyLog(MemoryEventLog):
    """`broken=True` 时读近期事件就抛存储错误（磁盘满、库被锁住）。"""

    broken = False

    def recent(self, since_ms: int, until_ms: int) -> Sequence[SentinelEvent]:
        if self.broken:
            raise StorageError("database is locked")
        return super().recent(since_ms, until_ms)


class FailingStore:
    """包一层真实存储：第 `fail_on` 次写事件时抛错。"""

    def __init__(self, repo: MarketRepo, fail_on: int) -> None:
        self._repo, self._fail_on, self.writes = repo, fail_on, 0

    def insert_sentinel_events(self, events: Sequence[SentinelEvent]) -> int:
        self.writes += 1
        if self.writes == self._fail_on:
            raise StorageError("disk is full")
        return self._repo.insert_sentinel_events(events)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._repo, name)


# ---------------------------------------------------------------- 事件簿：写到一半失败
def test_partial_write_reports_what_was_saved(repo: MarketRepo) -> None:
    store = FailingStore(repo, fail_on=3)
    log = StoreEventLog(store)
    batch = [event(f"k{i}", T0 + i) for i in range(4)]
    with pytest.raises(EventWriteError) as caught:
        log.add(batch)
    assert [e.dedup_key for e in caught.value.saved] == ["k0", "k1"]
    assert isinstance(caught.value.__cause__, StorageError)
    assert [e.dedup_key for e in repo.sentinel_events(0, T0 + HOUR)] == ["k0", "k1"]


def test_failure_on_the_first_write_reports_nothing_saved(repo: MarketRepo) -> None:
    log = StoreEventLog(FailingStore(repo, fail_on=1))
    with pytest.raises(EventWriteError) as caught:
        log.add([event("k0", T0)])
    assert caught.value.saved == ()


# ---------------------------------------------------------------- Runner：下一轮补报
def _first_edge_step(
    runner: Runner, frames: History, fake: FakeCalcs, rules: StructureRules
) -> tuple[Any, Any, int]:
    """走到第一个「本轮出了边沿事件（拐点确认）」的步，返回它之前的状态、快照与该步时刻。"""
    states, prev, log = init_states(fake.calcs(), rules), None, MemoryEventLog()
    for t_ms in step_times(T0, END, STEP):
        result = runner.run(
            states, frames.frame(t_ms), NO_EXTRAS, prev, log, isolate=True, eager_profile=False
        )
        if any(e.rule_id == "pivot_confirmed" for e in result.events):
            return states, prev, t_ms
        states, prev = result.states, result.next_prev
    raise AssertionError("造数里应当有拐点确认")


def test_failed_sentinel_round_is_retried_against_the_old_snapshot(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    frames = history(repo, structure_rules)
    runner = Runner(fake.calcs(), structure_rules, sentinel_cfg, "BTC")
    states, prev, t_ms = _first_edge_step(runner, frames, fake, structure_rules)
    assert prev is not None

    log = FlakyLog()
    log.broken = True
    failed = runner.run(
        states, frames.frame(t_ms), NO_EXTRAS, prev, log, isolate=True, eager_profile=False
    )
    assert failed.failed == (PART_SENTINELS,)
    assert failed.events == ()
    assert failed.snapshot.ts_ms == t_ms
    assert failed.next_prev is prev  # 故障那一轮的快照不当作「上一轮」

    log.broken = False
    retried = runner.run(
        failed.states, frames.frame(t_ms + STEP), NO_EXTRAS, failed.next_prev, log,
        isolate=True, eager_profile=False,
    )  # fmt: skip
    assert "pivot_confirmed" in {e.rule_id for e in retried.events}  # 上一轮没报成的，这一轮补上
    assert retried.next_prev is retried.snapshot

    # 对照：照旧把故障轮的快照当上一轮，这次拐点确认就再也不会报
    lost = runner.run(
        failed.states, frames.frame(t_ms + STEP), NO_EXTRAS, failed.snapshot, MemoryEventLog(),
        isolate=True, eager_profile=False,
    )  # fmt: skip
    assert "pivot_confirmed" not in {e.rule_id for e in lost.events}


def _busy_step(
    runner: Runner, frames: History, fake: FakeCalcs, rules: StructureRules
) -> tuple[Any, Any, int, tuple[SentinelEvent, ...]]:
    """走到第一个「一轮出了不止一条事件」的步：返回它之前的状态、快照、该步时刻与应出的事件。"""
    states, prev, log = init_states(fake.calcs(), rules), None, MemoryEventLog()
    for t_ms in step_times(T0, END, STEP):
        result = runner.run(
            states, frames.frame(t_ms), NO_EXTRAS, prev, log, isolate=True, eager_profile=False
        )
        if len(result.events) >= 2:
            return states, prev, t_ms, result.events
        states, prev = result.states, result.next_prev
    raise AssertionError("造数里应当有一轮出多条事件")


def test_partially_written_round_still_hands_over_the_saved_events(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    frames = history(repo, structure_rules, LAST_HOURS)
    runner = Runner(fake.calcs(), structure_rules, sentinel_cfg, "BTC")
    states, prev, t_ms, expected = _busy_step(runner, frames, fake, structure_rules)

    store = FailingStore(repo, fail_on=2)  # 第二条写库时坏掉
    broken = runner.run(states, frames.frame(t_ms), NO_EXTRAS, prev, StoreEventLog(store),
                        isolate=True, eager_profile=False)  # fmt: skip
    assert broken.failed == (PART_SENTINELS,)
    # 已经落库的那一条照样交出去（它会出现在页面上，也必须进推送队列）
    assert [e.id for e in broken.events] == [expected[0].id]
    assert broken.next_prev is prev

    healed = runner.run(
        broken.states, frames.frame(t_ms + STEP), NO_EXTRAS, broken.next_prev,
        StoreEventLog(repo), isolate=True, eager_profile=False,
    )  # fmt: skip
    keys = [e.dedup_key for e in healed.events]
    assert expected[0].dedup_key not in keys  # 已落库的不重复
    assert {e.dedup_key for e in expected[1:]} <= set(keys)  # 没写成的下一轮补上
    stored = [e.dedup_key for e in repo.sentinel_events(0, END + HOUR)]
    assert len(stored) == len(set(stored))


def test_sentinel_failure_is_not_swallowed_in_replay(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    frames = history(repo, structure_rules)
    runner = Runner(fake.calcs(), structure_rules, sentinel_cfg, "BTC")
    states, prev, t_ms = _first_edge_step(runner, frames, fake, structure_rules)
    log = FlakyLog()
    log.broken = True
    with pytest.raises(StorageError):
        runner.run(states, frames.frame(t_ms), NO_EXTRAS, prev, log,
                   isolate=False, eager_profile=False)  # fmt: skip
