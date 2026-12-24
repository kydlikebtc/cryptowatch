"""跨轮的阶段停留：第一轮不装知道、停留不重复记、断档与故障如实处理、旧信号照常了结。"""

from __future__ import annotations

import dataclasses
import itertools
import logging
from collections.abc import Iterator
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from common.clock import FixedClock
from contract import SqueezeBlock, SqueezeRules, dump_envelope, parse_squeeze_envelope
from squeeze.attribution import BackfillConfig
from squeeze.collecting import ScanBudget, ScanInterruptedError
from squeeze.domain import DeepRow
from squeeze.publisher import build_envelopes
from squeeze.rules import load_rules
from squeeze.scan import ScanResult, run_scan
from squeeze.storage import RunRecord, SignalDraft, SqueezeRepo, create_db_engine
from squeeze.testing import (
    FakeCollector,
    make_klines,
    make_market,
    make_oi_hist,
    make_scenario,
    mark_observed,
)

from .old_squeeze_db import NOW as OLD_NOW
from .old_squeeze_db import OLD_ROWS, fill_old_database, url_of

M15 = 900_000
HOUR_MS = 3_600_000
ROUND_MS = 600_000
NOW = 1_800_000_000_000 - 1_800_000_000_000 % M15
CFG = BackfillConfig(give_up_h=48.0, max_signals=100)
BUDGET = ScanBudget(exchange_s=300.0)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 'scan.db'}"))
    yield repo
    repo.close()


async def _scan(
    repo: SqueezeRepo,
    rules: SqueezeRules,
    at_ms: int,
    collectors: tuple[FakeCollector, ...] | None = None,
) -> SqueezeBlock:
    result: ScanResult = await run_scan(
        list(collectors or make_scenario(at_ms)), repo, rules, FixedClock(at_ms), CFG
    )
    envelope, _core = build_envelopes(result, generated_ms=at_ms, cadence_s=600)
    parsed = parse_squeeze_envelope(dump_envelope(envelope))  # 每一轮都得过契约校验
    assert parsed.payload == result.squeeze
    return result.squeeze


def _entered(block: SqueezeBlock) -> dict[tuple[str, str], int | None]:
    return {(c.exchange, c.sym): c.stage_entered_ms for c in block.candidates}


def _signals(block: SqueezeBlock) -> list[tuple[str, str, str, str | None, int]]:
    return sorted(
        (s.exchange, s.sym, s.stage_code, s.prev_stage_code, s.triggered_ms) for s in block.signals
    )


def _moved(at_ms: int, sym: str, chg_24h_pct: float) -> tuple[FakeCollector, FakeCollector]:
    """场景里把币安某个币的 24h 涨幅改掉（用来让它换阶段）。"""
    binance, okx = make_scenario(at_ms)
    universe = tuple(
        dataclasses.replace(m, chg_24h_pct=chg_24h_pct) if m.sym == sym else m
        for m in binance.universe
    )
    return dataclasses.replace(binance, universe=universe), okx


def _events(caplog: pytest.LogCaptureFixture, name: str) -> list[dict[str, Any]]:
    return [vars(r)["ctx"] for r in caplog.records if r.getMessage() == name]


async def test_first_round_after_the_upgrade_neither_signals_nor_invents_a_time(
    repo: SqueezeRepo, rules: SqueezeRules, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    first = await _scan(repo, rules, NOW)
    assert len(first.candidates) == 3
    assert set(_entered(first).values()) == {None}
    assert first.signals == ()
    logged = _events(caplog, "stage_baseline_only")
    assert [(e["exchange"], e["reason"], e["active"]) for e in logged] == [
        ("binance", "no_history", 2),
        ("okx", "no_history", 1),
    ]

    # 一直待在里面：时刻仍然不明，也仍然没有信号。
    second = await _scan(repo, rules, NOW + ROUND_MS)
    assert set(_entered(second).values()) == {None}
    assert second.signals == ()


async def test_only_entering_a_stage_signals(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    await _scan(repo, rules, NOW)
    t1 = NOW + ROUND_MS
    moved = await _scan(repo, rules, t1, _moved(t1, "MID", 45.0))  # 常规观察 → 主升暴拉
    assert _signals(moved) == [("binance", "MID", "PUMPING", "WATCH", t1)]
    assert _entered(moved)["binance", "MID"] == t1
    assert _entered(moved)["binance", "PUMP"] is None

    # 远超冷却期仍待在里面：不再重复记，进入时刻不变。
    at_ms = t1
    for _ in range(40):
        at_ms += ROUND_MS
        later = await _scan(repo, rules, at_ms, _moved(at_ms, "MID", 45.0))
    assert _signals(later) == [("binance", "MID", "PUMPING", "WATCH", t1)]
    assert _entered(later)["binance", "MID"] == t1


async def test_flapping_is_held_back_by_the_cooldown(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    await _scan(repo, rules, NOW)
    for i, chg in enumerate((45.0, 9.0, 45.0), start=1):
        at_ms = NOW + i * ROUND_MS
        block = await _scan(repo, rules, at_ms, _moved(at_ms, "MID", chg))
    assert _signals(block) == [("binance", "MID", "PUMPING", "WATCH", NOW + ROUND_MS)]
    assert _entered(block)["binance", "MID"] == at_ms  # 停留时长仍按最近一次进入算


@pytest.mark.parametrize("broken_step", ["insert_signals", "save_stage_spells"])
async def test_round_dying_halfway_neither_loses_nor_repeats_a_signal(
    repo: SqueezeRepo, rules: SqueezeRules, monkeypatch: pytest.MonkeyPatch, broken_step: str
) -> None:
    """写信号、写阶段记录之间断掉（磁盘满、被杀）：下一轮补上缺的那一半，信号恰好一条。"""
    await _scan(repo, rules, NOW)

    def crash(*_args: object) -> None:
        raise RuntimeError("模拟中途崩溃")

    at_ms = NOW + ROUND_MS
    with monkeypatch.context() as patch:
        patch.setattr(repo, broken_step, crash)
        with pytest.raises(RuntimeError, match="模拟中途崩溃"):
            await _scan(repo, rules, at_ms, _moved(at_ms, "MID", 45.0))

    at_ms += ROUND_MS
    block = await _scan(repo, rules, at_ms, _moved(at_ms, "MID", 45.0))
    assert [s[:4] for s in _signals(block)] == [("binance", "MID", "PUMPING", "WATCH")]
    assert _entered(block)["binance", "MID"] == at_ms


async def test_failed_exchange_keeps_its_records(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    """币安整体失败两轮（没超过 30 分钟）：恢复后停留时长接着算，不产生假的「进入」。"""
    mark_observed(repo, NOW - ROUND_MS)
    await _scan(repo, rules, NOW)
    before = {s.key: s for s in repo.stage_spells() if s.exchange == "binance"}
    for i in (1, 2):
        binance, okx = make_scenario(NOW + i * ROUND_MS)
        broken = dataclasses.replace(binance, fail=frozenset({"fetch_universe"}))
        await _scan(repo, rules, NOW + i * ROUND_MS, (broken, okx))
    assert {s.key: s for s in repo.stage_spells() if s.exchange == "binance"} == before

    back = await _scan(repo, rules, NOW + 3 * ROUND_MS)
    assert _entered(back)["binance", "HOT"] == NOW
    assert len(back.signals) == 3
    assert {s.triggered_ms for s in back.signals} == {NOW}


def _borderline(at_ms: int) -> tuple[FakeCollector, FakeCollector]:
    """场景里把币安 HOT 的分数压到 64：潜伏的门槛是 56，少算「无现货」的 20 分就掉档。"""
    binance, okx = make_scenario(at_ms)
    flat = make_oi_hist(at_ms, 15e6, 15e6, 15e6)
    deep = tuple(
        dataclasses.replace(d, oi_hist=flat, top_ls=1.0, glb_ls=1.0, fr_int_h=8)
        if d.inst_id == "HOTUSDT"
        else d
        for d in binance.deep
    )
    return dataclasses.replace(binance, deep=deep), okx


@pytest.mark.parametrize("broken", ["statistics", "spot_list"])
async def test_partly_failed_round_is_not_a_departure_and_return(
    repo: SqueezeRepo, rules: SqueezeRules, broken: str
) -> None:
    """统计端点或现货清单挂了一轮：分数集体偏低，恢复后不能当成又进入了一次。"""
    mark_observed(repo, NOW - ROUND_MS)
    at_ms = NOW
    for _ in range(38):  # 停留超过冷却期：这时再「进入」就压不住了
        await _scan(repo, rules, at_ms, _borderline(at_ms))
        at_ms += ROUND_MS
    binance, okx = _borderline(at_ms)
    if broken == "statistics":
        bare = tuple(DeepRow(exchange=d.exchange, inst_id=d.inst_id) for d in binance.deep)
        binance = dataclasses.replace(binance, deep=bare)
    else:
        binance = dataclasses.replace(binance, fail=frozenset({"fetch_spot_bases"}))
    degraded = await _scan(repo, rules, at_ms, (binance, okx))
    assert ("binance", "HOT", "STEALTH") not in {
        (c.exchange, c.sym, c.stage_code) for c in degraded.candidates
    }

    at_ms += ROUND_MS
    back = await _scan(repo, rules, at_ms, _borderline(at_ms))
    assert _entered(back)["binance", "HOT"] == NOW
    assert {s.triggered_ms for s in back.signals} == {NOW}


async def test_long_outage_starts_over_without_a_burst_of_signals(
    repo: SqueezeRepo, rules: SqueezeRules, caplog: pytest.LogCaptureFixture
) -> None:
    mark_observed(repo, NOW - ROUND_MS)
    await _scan(repo, rules, NOW)
    caplog.set_level(logging.WARNING)
    late = NOW + 8 * HOUR_MS  # 停了 8 小时：连冷却期都过了
    block = await _scan(repo, rules, late)
    assert {s.triggered_ms for s in block.signals} == {NOW}
    assert set(_entered(block).values()) == {None}
    assert [e["reason"] for e in _events(caplog, "stage_baseline_only")] == ["interrupted"] * 2


class _DozingClock:
    """采集开始后，前几次读时钟之间各睡一觉。"""

    def __init__(self, at_ms: int, naps_ms: list[int]) -> None:
        self._now_ms = at_ms
        self._naps = naps_ms
        self._collecting = False

    def now_ms(self) -> int:
        if self._collecting and self._naps:
            self._now_ms += self._naps.pop(0)
            self._collecting = False
        else:
            self._collecting = True
        return self._now_ms


async def test_sleeping_through_the_collection_does_not_backdate_a_signal(
    repo: SqueezeRepo, rules: SqueezeRules, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    await _scan(repo, rules, NOW)
    at_ms, nap_ms = NOW + ROUND_MS, 8 * HOUR_MS
    woke_ms = at_ms + nap_ms
    collectors = _moved(woke_ms, "MID", 45.0)
    result = await run_scan(
        list(collectors), repo, rules, _DozingClock(at_ms, [nap_ms]), CFG, budget=BUDGET
    )
    assert result.squeeze.run.started_ms == woke_ms
    assert result.squeeze.signals == ()
    assert [c.calls.count(("fetch_universe", None)) for c in collectors] == [2, 2]
    (logged,) = _events(caplog, "scan_interrupted")
    assert (logged["elapsed_s"], logged["decision"]) == (8 * 3600, "collect_again")
    assert {e["reason"] for e in _events(caplog, "stage_baseline_only")[2:]} == {"interrupted"}
    # 醒来后的下一轮照常衔接，不再算中断。
    before = len(_events(caplog, "stage_baseline_only"))
    await _scan(repo, rules, woke_ms + ROUND_MS)
    assert len(_events(caplog, "stage_baseline_only")) == before


async def test_a_night_of_short_wakes_gives_the_round_up(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    clock = _DozingClock(NOW, [HOUR_MS] * 3)
    with pytest.raises(ScanInterruptedError):
        await run_scan(list(make_scenario(NOW)), repo, rules, clock, CFG, budget=BUDGET)
    assert repo.stage_spells() == ()
    assert repo.recent_signals(10) == ()


async def test_a_slow_but_awake_collection_is_kept(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    clock = _DozingClock(NOW, [350_000])
    result = await run_scan(list(make_scenario(NOW)), repo, rules, clock, CFG, budget=BUDGET)
    assert result.squeeze.run.started_ms == NOW


async def test_old_rule_file_keeps_repeating_after_the_cooldown(
    repo: SqueezeRepo, tmp_path: Path
) -> None:
    """用 `SQUEEZE_RULES_PATH` 指回 v0.1：第一轮就记，停留时每过冷却期再记一条。"""
    path = tmp_path / "v0_1.json"
    path.write_text(
        resources.files("squeeze.rules").joinpath("v0_1.json").read_text("utf-8"), encoding="utf-8"
    )
    old = load_rules(path)
    assert len((await _scan(repo, old, NOW)).signals) == 3
    assert len((await _scan(repo, old, NOW + HOUR_MS)).signals) == 3
    block = await _scan(repo, old, NOW + 6 * HOUR_MS)
    assert len(block.signals) == 6
    assert block.stage_perf == ()
    assert set(_entered(block).values()) == {None}


# ---------------------------------------------------------------- 旧信号照常了结


def _old_signals(repo: SqueezeRepo, *triggered_ms: int) -> tuple[int, ...]:
    run = RunRecord(NOW, NOW, "v0.1", 1, 1, 1, 1, ())
    drafts = [
        SignalDraft("binance", "HOT", "HOTUSDT", "STEALTH", 60, 1.0, at_ms, "{}")
        for at_ms in triggered_ms
    ]
    return repo.insert_signals(repo.save_run(run), drafts)


async def test_signals_of_the_previous_version_still_get_outcomes_and_give_ups(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    recent, stale, ancient = NOW - 5 * HOUR_MS, NOW - 60 * HOUR_MS, NOW - 30 * 24 * HOUR_MS
    ids = _old_signals(repo, recent, stale, ancient)
    binance, okx = make_scenario(NOW)
    klines = {"HOTUSDT": make_klines(recent, [1.0 + 0.01 * (i + 1) for i in range(16)])}
    block = await _scan(repo, rules, NOW, (dataclasses.replace(binance, klines=klines), okx))
    rows = {int(s.id): s for s in block.signals}

    filled = rows[ids[0]]
    assert filled.outcomes.h4 is not None
    assert (filled.given_up_h, filled.prev_stage_code) == ((), None)
    assert rows[ids[1]].given_up_h == (4,)  # 过了 4h + 48h 期限；24h 还会再试
    assert rows[ids[2]].given_up_h == (4, 24, 48, 72)  # 比回看期还老，也说清楚不会再有

    # 旧的阶段统计保留一个版本，照旧不分版本；新的只算现行版本。
    assert {s.stage_code: s.count for s in block.stage_stats}["STEALTH"] == 2
    assert block.stage_perf == ()


async def test_window_still_tried_this_round_is_not_called_given_up(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    """扫描要好几分钟：期限落在这一轮开始之后的窗口，本轮还试过，下一轮才算放弃。"""

    class _SlowClock:
        """第一次读是这一轮的开始，之后都是 4 分钟后。"""

        def __init__(self) -> None:
            self._times = itertools.chain([NOW], itertools.repeat(NOW + 4 * 60_000))

        def now_ms(self) -> int:
            return next(self._times)

    deadline = NOW + 60_000
    _old_signals(repo, deadline - 52 * HOUR_MS - M15)  # 4h 窗口 + 48h 期限 + 15 分钟
    result = await run_scan(list(make_scenario(NOW)), repo, rules, _SlowClock(), CFG)
    assert result.squeeze.run.finished_ms > deadline
    assert [s.given_up_h for s in result.squeeze.signals] == [()]
    later = await _scan(repo, rules, NOW + ROUND_MS)
    assert [s.given_up_h for s in later.signals] == [(4,)]


async def test_a_database_of_the_first_version_carries_on(
    tmp_path: Path, rules: SqueezeRules
) -> None:
    """旧库（没有阶段记录）直接换上新程序：第一轮只记现状，旧信号与归因一条不少。"""
    path = tmp_path / "old.db"
    fill_old_database(path)
    repo = SqueezeRepo(create_db_engine(url_of(path)))
    try:
        block = await _scan(repo, rules, OLD_NOW + ROUND_MS)
        assert {int(s.id) for s in block.signals} == {row[0] for row in OLD_ROWS["signals"]}
        kept = next(s for s in block.signals if s.id == "1")
        assert kept.outcomes.h4 is not None
        assert (kept.outcomes.h4.ret_pct, kept.prev_stage_code) == (2.5, None)
        assert set(_entered(block).values()) == {None}
        assert len(repo.stage_spells()) == 4
    finally:
        repo.close()


async def test_stage_perf_counts_only_the_current_rule_version(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    mark_observed(repo, NOW - ROUND_MS)
    _old_signals(repo, *(NOW - 10 * HOUR_MS - i for i in range(40)))
    block = await _scan(repo, rules, NOW)
    assert {(p.stage_code, p.period_d): p.n for p in block.stage_perf} == {
        ("PUMPING", 7): 1,
        ("STEALTH", 7): 2,
        ("PUMPING", 90): 1,
        ("STEALTH", 90): 2,
    }


async def test_unlisted_watch_contracts_are_followed_too(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    """低分的常规观察不进榜单，但得记着它：否则升阶段时说不出「由常规观察进入」。"""
    block = await _scan(repo, rules, NOW)
    assert "MID" not in {c.sym for c in block.candidates}
    assert make_market("binance", "MID").inst_id in {s.inst_id for s in repo.stage_spells()}
