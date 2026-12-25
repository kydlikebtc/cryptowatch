"""调度、状态文件、尾部缓存、跨轮计数、权重记账（小时读数见 `test_hourly_metrics.py`）。"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest

from chain.domain import BudgetMinute
from chain.errors import StorageError
from chain.runtime import states
from chain.runtime.budget_log import BudgetLog, build_budget_report
from chain.runtime.counters import INITIAL_COUNTERS, SentinelCounters, next_counters, warm_kinds
from chain.runtime.scheduler import keep_running, next_delay_s, run_every
from chain.runtime.status import ChainStatus, write_status
from chain.runtime.tailcache import TailCache
from chain.runtime.tuning import HOUR_MS, MINUTE_MS
from chain.testing import NOW_MS, MemoryChainStore
from contract import HlPositionsBlock
from contract.samples.hl_sample import build_hl_positions_block

HL = build_hl_positions_block()


# ---------------------------------------------------------------- 调度
def test_delay_counts_from_round_start() -> None:
    assert next_delay_s(10, 60) == 50
    assert next_delay_s(75, 60) == 0


async def test_run_every_survives_failures_and_stops() -> None:
    stop, seen = asyncio.Event(), []

    async def job() -> None:
        seen.append(1)
        if len(seen) == 3:
            stop.set()
        raise RuntimeError("这一轮坏了")

    assert await run_every(job, name="t", interval_s=0.001, stop=stop) == 3


async def test_keep_running_restarts_crashed_and_exited_tasks() -> None:
    starts: list[int] = []
    done = asyncio.Event()

    async def start() -> None:
        starts.append(1)
        if len(starts) == 1:
            raise RuntimeError("崩了")
        if len(starts) == 3:
            done.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(keep_running("t", start, restart_s=0.001))
    await asyncio.wait_for(done.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# ---------------------------------------------------------------- 状态文件
def test_status_file_is_atomic_json(tmp_path: Path) -> None:
    path = tmp_path / "data" / "chain.status.json"
    status = ChainStatus(NOW_MS, NOW_MS - 5, None, ("hl_positions",), 71.5, 40_000)
    assert write_status(path, status)
    body = json.loads(path.read_text())
    assert body["collected_ms"] == NOW_MS - 5
    assert body["published_ms"] is None
    assert body["coverage_pct"] == 71.5
    assert [p.name for p in path.parent.iterdir()] == ["chain.status.json"]
    assert body["publish_ok_1h"] is None, "没接上发布器时是「不知道」，不是 0"


def test_status_file_failure_is_not_fatal(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("占位")
    assert not write_status(tmp_path / "file" / "x.json", ChainStatus(1, None, None, (), None, 0))


# ---------------------------------------------------------------- 尾部缓存
def test_tail_cache_rereads_only_the_tail() -> None:
    rows, loads = list(range(100)), []

    def load(lo: int, hi: int) -> tuple[int, ...]:
        loads.append((lo, hi))
        return tuple(r for r in rows if lo <= r < hi)

    cache = TailCache(load, lambda r: r, tail_ms=10, reload_ms=50)
    assert cache.window(0, 60) == tuple(range(60))
    assert cache.window(5, 65) == tuple(range(5, 65))
    assert loads == [(0, 60), (50, 65)]
    rows.remove(55)  # 尾部被修正过：看得到
    assert 55 not in cache.window(6, 65)
    rows.remove(20)  # 更早的改动要等整段重读
    assert 20 in cache.window(7, 65)
    assert 20 not in cache.window(8, 110)
    assert loads[-1] == (8, 110)


def test_tail_cache_keeps_old_rows_when_load_fails() -> None:
    broken = False

    def load(lo: int, hi: int) -> tuple[int, ...]:
        if broken:
            raise StorageError("坏了")
        return tuple(range(lo, hi))

    cache = TailCache(load, lambda r: r, tail_ms=2, reload_ms=None)
    cache.window(0, 10)
    broken = True
    with pytest.raises(StorageError):
        cache.window(1, 11)
    broken = False
    assert cache.window(1, 12) == tuple(range(1, 12))


# ---------------------------------------------------------------- 跨轮计数
def step(
    prev: SentinelCounters, now_ms: int, hl: HlPositionsBlock | None = HL, *,
    market_ok: bool | None = True, coverage_min: float = 60, hl_enabled: bool = True,
    paused: bool = False,
) -> SentinelCounters:  # fmt: skip
    return next_counters(
        prev, now_ms=now_ms, hl_enabled=hl_enabled, hl=hl, market_ok=market_ok,
        coverage_min_pct=coverage_min, kinds=("hl", "health"), resume_ms=1_800_000,
        paused=paused,
    )  # fmt: skip


def test_magnet_rounds_accumulate_and_reset_on_label_change() -> None:
    one = step(INITIAL_COUNTERS, NOW_MS)
    two = step(one, NOW_MS + MINUTE_MS)
    assert (one.magnet_label_rounds, two.magnet_label_rounds) == (1, 2)
    flipped = step(replace(two, magnet_label="别的"), NOW_MS + 2 * MINUTE_MS)
    assert flipped.magnet_label_rounds == 1
    assert step(two, NOW_MS + 2 * MINUTE_MS, None).magnet_label_rounds == 0


def test_durations_start_once_and_clear() -> None:
    bad = step(INITIAL_COUNTERS, NOW_MS, None, market_ok=False)
    later = step(bad, NOW_MS + MINUTE_MS, None, market_ok=False)
    assert later.coverage_low_since_ms == later.marketdb_bad_since_ms == NOW_MS
    good = step(later, NOW_MS + 2 * MINUTE_MS)
    assert good.coverage_low_since_ms is None
    assert good.marketdb_bad_since_ms is None


def test_long_downtime_restarts_durations_but_not_seen_kinds() -> None:
    bad = step(INITIAL_COUNTERS, NOW_MS, None, market_ok=False)
    after = step(bad, NOW_MS + 3 * HOUR_MS, None, market_ok=False)
    assert after.coverage_low_since_ms == NOW_MS + 3 * HOUR_MS


def test_a_pause_restarts_durations_but_keeps_the_magnet_and_seen_kinds() -> None:
    """睡着的那段时间没有人在看，不能算进「持续了多久」；别的跨轮状态照旧接着。"""
    bad = step(INITIAL_COUNTERS, NOW_MS, market_ok=False, coverage_min=101)
    at_ms = NOW_MS + 10 * MINUTE_MS
    after = step(bad, at_ms, market_ok=False, coverage_min=101, paused=True)
    assert after.coverage_low_since_ms == after.marketdb_bad_since_ms == at_ms
    assert after.leaderboard_since_ms == at_ms
    assert after.magnet_label_rounds == bad.magnet_label_rounds + 1
    assert dict(after.kinds_seen)["hl"] == at_ms


def test_a_start_left_in_the_future_is_dropped() -> None:
    """时钟快过一天又校正回来：存下的起点落在未来，「持续了多久」会一直是负数，三项都不报。"""
    ahead_ms, back_ms = NOW_MS + 24 * HOUR_MS, NOW_MS + MINUTE_MS
    bad = step(INITIAL_COUNTERS, NOW_MS, market_ok=False, coverage_min=101)
    ahead = step(bad, ahead_ms, market_ok=False, coverage_min=101, paused=True)
    assert ahead.leaderboard_since_ms == ahead_ms
    back = step(ahead, back_ms, market_ok=False, coverage_min=101)
    assert back.coverage_low_since_ms == back.marketdb_bad_since_ms == back_ms
    assert back.leaderboard_since_ms == back_ms


def test_unconfigured_sources_are_not_timed() -> None:
    quiet = step(INITIAL_COUNTERS, NOW_MS, None, market_ok=None, hl_enabled=False)
    assert quiet.coverage_low_since_ms is None
    assert quiet.marketdb_bad_since_ms is None


def test_warm_kinds_expire() -> None:
    seen = step(INITIAL_COUNTERS, NOW_MS)
    assert warm_kinds(INITIAL_COUNTERS, NOW_MS, 1_800_000) == frozenset()
    assert warm_kinds(seen, NOW_MS + MINUTE_MS, 1_800_000) == {"hl", "health"}
    assert warm_kinds(seen, NOW_MS + HOUR_MS, 1_800_000) == frozenset()


def test_kinds_seen_in_the_future_are_forgotten() -> None:
    """时钟快过一天又校正回来：「见过」停在未来，断档之后的第一轮会被当成一直有数据而推送。"""
    ahead_ms, limit_ms = NOW_MS + 24 * HOUR_MS, 1_800_000
    ahead = step(INITIAL_COUNTERS, ahead_ms)
    assert warm_kinds(ahead, NOW_MS, limit_ms) == frozenset()
    assert warm_kinds(ahead, ahead_ms, limit_ms) == {"hl", "health"}
    blank = HL.model_copy(
        update={"price": None, "coverage": HL.coverage.model_copy(update={"pct": None})}
    )
    back = step(ahead, NOW_MS, blank)  # 校正之后还没有数据：不能留着等真实时间追上那一刻
    assert dict(back.kinds_seen) == {"health": NOW_MS}
    assert warm_kinds(back, ahead_ms, limit_ms) == frozenset()


def test_a_blank_block_does_not_count_as_seen() -> None:
    """没有价格、没有覆盖率的块只说明进程醒着，不说明数据到了。"""
    blank = HL.model_copy(
        update={"price": None, "coverage": HL.coverage.model_copy(update={"pct": None})}
    )
    seen = step(INITIAL_COUNTERS, NOW_MS)
    later = step(seen, NOW_MS + MINUTE_MS, blank)
    assert dict(later.kinds_seen) == {"hl": NOW_MS, "health": NOW_MS + MINUTE_MS}


def test_states_round_trip_and_discard() -> None:
    store = MemoryChainStore()
    counters = step(INITIAL_COUNTERS, NOW_MS)
    states.save(store, "k", counters, rule_version="v1", cursor_ms=1, now_ms=2)
    assert states.load_or_none(store, "k", SentinelCounters, "v1") == counters
    assert states.load_or_none(store, "k", SentinelCounters, "v2") is None
    assert states.load_or_none(store, "k", SentinelCounters, None) == counters
    assert states.load_or_none(store, "没有", SentinelCounters, "v1") is None
    record = store.load_calc_state("k")
    assert record is not None
    store.save_calc_state(replace(record, payload="{坏"))
    assert states.load_or_none(store, "k", SentinelCounters, "v1") is None


# ---------------------------------------------------------------- 权重记账
def minute(index: int, used: int = 600, n_429: int = 0) -> BudgetMinute:
    return BudgetMinute(NOW_MS + index * MINUTE_MS, used, used + 50, {"hot": used}, n_429, 1)


class Ledger:
    def __init__(self) -> None:
        self.rows: list[tuple[BudgetMinute, ...]] = []

    def drain_minutes(self) -> tuple[BudgetMinute, ...]:
        return self.rows.pop(0) if self.rows else ()


class FlakyStore(MemoryChainStore):
    broken = False

    def upsert_budget_minutes(self, rows):  # type: ignore[no-untyped-def]
        if self.broken:
            raise StorageError("写不进")
        return super().upsert_budget_minutes(rows)


async def test_budget_minutes_survive_a_failed_write() -> None:
    ledger, store = Ledger(), FlakyStore()
    log = BudgetLog(ledger, store)
    store.broken = True
    ledger.rows = [(minute(0, n_429=2),), (minute(1),)]
    await log.drain(NOW_MS + MINUTE_MS)
    assert store.budget_minutes(0, 2**60) == ()
    store.broken = False
    await log.drain(NOW_MS + 2 * MINUTE_MS)
    assert len(store.budget_minutes(0, 2**60)) == 2
    assert log.used_1h() == 1200
    assert log.rate_limited(NOW_MS + 5 * MINUTE_MS) == 2
    assert log.rate_limited(NOW_MS + 30 * MINUTE_MS) == 0


async def test_budget_log_restores_the_last_hour() -> None:
    store = MemoryChainStore()
    store.upsert_budget_minutes([minute(-90), minute(-10)])
    log = BudgetLog(Ledger(), store)
    await log.restore(NOW_MS)
    assert log.used_1h() == 600


def test_budget_report_numbers() -> None:
    rows = [minute(0, 400), minute(1, 800, n_429=1)]
    report = build_budget_report(rows, NOW_MS, NOW_MS + 5 * MINUTE_MS, limit_per_min=1200)
    assert report["minutes_missing"] == 3
    assert report["avg_per_min"] == 600
    assert report["avg_share_of_limit_pct"] == 50.0
    assert report["peak_60s"] == 850
    assert (report["n_429"], report["dropped"]) == (1, 2)
    assert report["by_category"]["hot"] == {"used": 1200, "share_pct": 100.0}
    assert report["by_category"]["cold"] == {"used": 0, "share_pct": 0.0}
    assert build_budget_report([], 0, MINUTE_MS, limit_per_min=1200)["peak_60s"] == 0
