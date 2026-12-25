"""主机休眠与断网：睡过的那一份作废重来；一所都没采到时保留原来的榜单，如实报数据源断开。"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from common.clock import FixedClock
from contract import SqueezeRules
from squeeze.collecting import ScanInterruptedError
from squeeze.scan import SourcesDownError, run_scan
from squeeze.storage import RoundPrices, SqueezeRepo, create_db_engine
from squeeze.testing import FakeCollector, make_klines, make_scenario

from .test_scan_stages import (
    BUDGET,
    CFG,
    HOUR_MS,
    NOW,
    ROUND_MS,
    _events,
    _old_signals,
    _scan,
)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[SqueezeRepo]:
    repo = SqueezeRepo(create_db_engine(f"sqlite:///{tmp_path / 'scan.db'}"))
    yield repo
    repo.close()


@dataclasses.dataclass
class _WallClock:
    now: int

    def now_ms(self) -> int:
        return self.now


class _NappingCollector(FakeCollector):
    """`naps_ms` 里的方法每调用一次，主机就先睡掉列表里的下一觉。"""

    clock: _WallClock
    naps_ms: dict[str, list[int]]

    def _enter(self, method: str, arg: object = None) -> None:
        if self.naps_ms.get(method):
            self.clock.now += self.naps_ms[method].pop(0)
        super()._enter(method, arg)


def _napping(
    clock: _WallClock, naps_ms: dict[str, list[int]], **changes: object
) -> tuple[_NappingCollector, FakeCollector]:
    binance, okx = make_scenario(clock.now)
    fields = {f.name: getattr(binance, f.name) for f in dataclasses.fields(binance)}
    napping = _NappingCollector(**{**fields, **changes})
    napping.clock, napping.naps_ms = clock, naps_ms
    return napping, okx


LIMITED = dataclasses.replace(CFG, budget_s=120.0)


async def test_sleeping_through_the_backfill_collects_again(
    repo: SqueezeRepo, rules: SqueezeRules, caplog: pytest.LogCaptureFixture
) -> None:
    """采集完、回填时睡了 8 小时：不能把睡前的榜单当成刚生成的发出去；已经填好的归因留着。"""
    caplog.set_level(logging.INFO)
    due = NOW - 5 * HOUR_MS
    (signal_id,) = _old_signals(repo, due)
    clock, nap_ms = _WallClock(NOW), 8 * HOUR_MS
    klines = {"HOTUSDT": make_klines(due, [1.0] * 16)}
    collectors = _napping(clock, {"fetch_klines_15m": [nap_ms]}, klines=klines)
    result = await run_scan(list(collectors), repo, rules, clock, LIMITED, budget=BUDGET)
    assert result.squeeze.run.started_ms == NOW + nap_ms
    assert {c.updated_ms for c in result.squeeze.candidates} == {NOW + nap_ms}
    assert [c.calls.count(("fetch_universe", None)) for c in collectors] == [2, 2]
    (logged,) = _events(caplog, "scan_interrupted")
    assert (logged["stage"], logged["attempt"], logged["budget_s"]) == ("backfill", 1, 420.0)
    assert logged["decision"] == "collect_again"
    (row,) = result.squeeze.signals
    assert row.id == str(signal_id)
    assert row.outcomes.h4 is not None
    assert result.squeeze.run.id == "2"  # 作废的那次没有落库（1 是旧信号自己的那轮）


async def test_collecting_again_measures_four_hours_back_from_the_new_start(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    """采集途中睡了 8 小时再重采：4 小时涨跌的参考价按新的开始时刻取，不能沿用睡前取到的。"""
    nap_ms = 8 * HOUR_MS
    for at_ms, price in ((NOW - 4 * HOUR_MS, 0.5), (NOW + nap_ms - 4 * HOUR_MS, 0.8)):
        repo.archive.save_prices(RoundPrices("binance", at_ms, {"HOTUSDT": price}, ()))
    clock = _WallClock(NOW)
    collectors = _napping(clock, {"fetch_universe": [nap_ms]})
    result = await run_scan(list(collectors), repo, rules, clock, LIMITED, budget=BUDGET)
    assert result.squeeze.run.started_ms == NOW + nap_ms
    (hot,) = (c for c in result.squeeze.candidates if c.inst_id == "HOTUSDT")
    assert hot.chg_4h_pct == pytest.approx((hot.price / 0.8 - 1) * 100, abs=0.01)


async def test_naps_in_either_stage_share_the_same_three_attempts(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    _old_signals(repo, NOW - 5 * HOUR_MS)
    naps = {"fetch_universe": [HOUR_MS], "fetch_klines_15m": [HOUR_MS] * 2}
    clock = _WallClock(NOW)
    collectors = _napping(clock, naps)
    with pytest.raises(ScanInterruptedError):
        await run_scan(list(collectors), repo, rules, clock, LIMITED, budget=BUDGET)
    assert collectors[0].calls.count(("fetch_universe", None)) == 3
    assert (repo.load_candidates(), repo.stage_spells(), repo.load_run(2)) == ((), (), None)


async def test_a_slow_but_awake_backfill_is_kept(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    """采集与回填都把预算用满、再加上余量，仍然算醒着。"""
    _old_signals(repo, NOW - 5 * HOUR_MS)
    clock = _WallClock(NOW)
    naps = {"fetch_universe": [360_000], "fetch_klines_15m": [120_000]}
    collectors = _napping(clock, naps)
    result = await run_scan(list(collectors), repo, rules, clock, LIMITED, budget=BUDGET)
    assert result.squeeze.run.started_ms == NOW


@pytest.mark.parametrize("asleep", [True, False])
async def test_waking_up_without_a_network_keeps_the_last_board(
    repo: SqueezeRepo, rules: SqueezeRules, caplog: pytest.LogCaptureFixture, asleep: bool
) -> None:
    """醒来网络还没通：采集途中睡着后重采，或空闲时睡着后新开一轮，都不能拿空榜单覆盖原来的。"""
    before = await _scan(repo, rules, NOW)
    spells = repo.stage_spells()
    _old_signals(repo, NOW - 5 * HOUR_MS)
    clock = _WallClock(NOW + ROUND_MS)
    naps = {"fetch_universe": [8 * HOUR_MS] if asleep else []}
    binance, okx = _napping(clock, naps, fail=frozenset({"fetch_universe"}))
    dead = dataclasses.replace(okx, fail=frozenset({"fetch_universe"}))
    caplog.set_level(logging.INFO)
    with pytest.raises(SourcesDownError) as down:
        await run_scan([binance, dead], repo, rules, clock, LIMITED, budget=BUDGET)
    assert len(_events(caplog, "scan_interrupted")) == int(asleep)
    assert [(h.source, h.ok) for h in down.value.core.data_health] == [
        ("binance.rest", False),
        ("okx.rest", False),
    ]
    assert repo.load_candidates() == before.candidates
    assert repo.stage_spells() == spells
    assert repo.load_run(3) is None  # 1 是正常那轮，2 是旧信号自己的
    asked = {method for c in (binance, dead) for method, _ in c.calls}
    assert asked == {"fetch_universe"}  # 都连不上，就别再去要归因的 K 线
    (logged,) = _events(caplog, "scan_collected_nothing")
    assert len(logged["failures"]) == 2


async def test_deep_scan_that_brings_nothing_back_is_an_outage_too(
    repo: SqueezeRepo, rules: SqueezeRules
) -> None:
    """全市场取到之后才断网：没有一个合约评出分数，采集器自报的健康却还没到失败阈值。"""
    dead = [dataclasses.replace(c, deep=()) for c in make_scenario(NOW)]
    with pytest.raises(SourcesDownError) as down:
        await run_scan(dead, repo, rules, FixedClock(NOW), CFG)
    assert [h.ok for h in down.value.core.data_health] == [False, False]
    assert all("没有一个合约" in (h.error or "") for h in down.value.core.data_health)


async def test_a_quiet_market_is_not_an_outage(repo: SqueezeRepo, rules: SqueezeRules) -> None:
    """全市场取到了，只是没有合约过粗筛：空榜单就是事实，照常落库发布，不能说成数据源断开。"""
    await _scan(repo, rules, NOW)
    prefilter = rules.prefilter.model_copy(update={"min_vol_24h_usd": 1e15})
    strict = rules.model_copy(update={"prefilter": prefilter})
    clock = FixedClock(NOW + ROUND_MS)
    dead_okx = dataclasses.replace(make_scenario(NOW)[1], fail=frozenset({"fetch_universe"}))
    result = await run_scan([make_scenario(NOW)[0], dead_okx], repo, strict, clock, CFG)
    assert (result.squeeze.candidates, result.scored) == ((), ())
    assert [h.ok for h in result.core.data_health] == [True, False]
    assert repo.load_candidates() == ()


@pytest.mark.parametrize("discarded_by", ["nap", "outage"])
async def test_errors_of_a_discarded_scan_do_not_leak_into_the_next_one(
    repo: SqueezeRepo, rules: SqueezeRules, discarded_by: str
) -> None:
    """作废的那一份里攒下的采集错误，不能算到之后成功的那一轮头上。"""
    clock = _WallClock(NOW)
    naps = {"fetch_universe": [8 * HOUR_MS] if discarded_by == "nap" else []}
    binance, okx = _napping(clock, naps)
    leftovers = ["binance:HOTUSDT:oi:睡前的错误"]

    def pop_errors() -> tuple[str, ...]:
        taken = tuple(leftovers)
        leftovers.clear()
        return taken

    binance.pop_errors = pop_errors  # type: ignore[attr-defined]
    if discarded_by == "outage":
        dead = dataclasses.replace(okx, universe=())
        healthy, binance.universe = binance.universe, ()
        with pytest.raises(SourcesDownError):
            await run_scan([binance, dead], repo, rules, clock, LIMITED, budget=BUDGET)
        binance.universe = healthy
    result = await run_scan([binance, okx], repo, rules, clock, LIMITED, budget=BUDGET)
    assert not [e for e in result.squeeze.run.errors if "睡前的错误" in e]
