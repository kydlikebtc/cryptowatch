"""P2 的管家：安排状态重建（失败重试、历史被往前回补后从零重建、停机时放弃）与推送入队。"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from market.rules.structure_model import StructureRules
from market.runtime.barcache import BarCache
from market.runtime.p2.bootstrap import Bootstrap, Restored
from market.runtime.p2.live import LiveFrames, LiveParams
from market.runtime.p2.pipeline import P2Inputs, P2Pipeline
from market.runtime.p2.runner import Runner
from market.runtime.p2.service import P2Service
from market.runtime.tuning import Tuning
from market.sentinel.types import EngineCfg
from market.storage import StorageError
from market.storage.repo import MarketRepo

from .p2_fakes import DAY, HOUR, MIN, T0, FakeCalcs, seed_bars

MINUTES = 1440
NOW = T0 + MINUTES * MIN + 30_000
TUNING = Tuning(p2_rebuild_retry_s=600, p2_history_grow_min=1440, p2_history_settle_s=300)


class Ticker:
    """可拨动的单调时钟（秒）。"""

    def __init__(self) -> None:
        self.now_s = 1000.0

    def __call__(self) -> float:
        return self.now_s


def manager(
    repo: MarketRepo, rules: StructureRules, cfg: EngineCfg, fake: FakeCalcs, ticker: Ticker,
    submit: Any = None,
) -> P2Service:  # fmt: skip
    calcs = fake.calcs()
    params = LiveParams(
        perp_start_ms=lambda now_ms: now_ms - 30 * DAY, side_window_days=45,
        htf_limits={"1d": 400, "1w": 200}, dvol_stale_ms=HOUR,
    )  # fmt: skip
    pipeline = P2Pipeline(
        Runner(calcs, rules, cfg, "BTC"), repo,
        LiveFrames(repo, rules, "BTC", BarCache(repo), params),
    )  # fmt: skip
    bootstrap = Bootstrap(Runner(calcs, rules, cfg, "BTC"), repo, TUNING)
    return P2Service(pipeline, bootstrap, repo, TUNING, submit, monotonic=ticker)


class Stand:
    """状态准备器的替身：前几次失败 / 空手而归，之后交给真的。"""

    def __init__(self, real: Bootstrap, outcomes: list[Any]) -> None:
        self.runner = real.runner
        self._real = real
        self._outcomes = outcomes
        self.calls: list[bool] = []

    def restore(
        self, now_ms: int, *, fresh: bool = False, should_stop: Callable[[], bool] = lambda: False
    ) -> Restored | None:
        self.calls.append(fresh)
        if self._outcomes:
            outcome = self._outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return None
        return self._real.restore(now_ms, fresh=fresh, should_stop=should_stop)


async def test_the_rebuild_waits_while_history_is_still_being_backfilled(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """停机超过增量补拉上限后重启：缺口由后台回补去填，填完之前重建会漏掉那一段 K 线。"""
    seed_bars(repo, MINUTES)
    backfilling = [True]
    p2 = manager(repo, structure_rules, sentinel_cfg, fake, Ticker())
    p2.hold = lambda: backfilling[0]
    stand = Stand(p2.bootstrap, [])
    p2.bootstrap = stand  # type: ignore[assignment]

    with caplog.at_level("INFO"):
        await p2.prepare(NOW, wait=True)
        await p2.prepare(NOW + MIN, wait=True)
    assert (stand.calls, p2.pipeline.ready) == ([], False)  # 一次都没启动
    assert [r.message for r in caplog.records].count("p2_restore_held") == 1  # 只说一次，不刷屏
    skipped = p2.pipeline.run(P2Inputs(NOW + MIN, 97_000.0))
    assert set(skipped.skipped) == {"range", "pivots", "sentinels"}

    backfilling[0] = False
    await p2.prepare(NOW + 2 * MIN, wait=True)
    assert (stand.calls, p2.pipeline.ready) == ([False], True)


async def test_a_failed_rebuild_is_retried_only_after_a_pause(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    seed_bars(repo, MINUTES)
    ticker = Ticker()
    p2 = manager(repo, structure_rules, sentinel_cfg, fake, ticker)
    stand = Stand(p2.bootstrap, [StorageError("库被锁住了"), None])
    p2.bootstrap = stand  # type: ignore[assignment]

    await p2.prepare(NOW, wait=True)
    assert (stand.calls, p2.pipeline.ready) == ([False], False)
    skipped = p2.pipeline.run(P2Inputs(NOW, 97_000.0))
    assert set(skipped.skipped) == {"range", "pivots", "sentinels"}  # 没准备好：整轮跳过并说明

    ticker.now_s += 599
    await p2.prepare(NOW, wait=True)
    assert len(stand.calls) == 1  # 还没到重试的时候

    ticker.now_s += 2
    await p2.prepare(NOW, wait=True)  # 这次库里「还没有历史」
    assert (len(stand.calls), p2.pipeline.ready) == (2, False)

    ticker.now_s += 601
    await p2.prepare(NOW, wait=True)
    assert (len(stand.calls), p2.pipeline.ready) == (3, True)
    await p2.prepare(NOW, wait=True)
    assert len(stand.calls) == 3  # 准备好之后不再重建


async def test_history_filled_in_backwards_triggers_a_rebuild_from_scratch_once_it_settles(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    seed_bars(repo, MINUTES)
    ticker = Ticker()
    p2 = manager(repo, structure_rules, sentinel_cfg, fake, ticker)
    stand = Stand(p2.bootstrap, [])
    p2.bootstrap = stand  # type: ignore[assignment]
    await p2.prepare(NOW, wait=True)
    assert p2.pipeline.meta is not None
    assert p2.pipeline.meta.history_from_ms == T0

    seed_bars(repo, 600, start=-600)  # 往前多了 10 小时：不到阈值（1 天），不值得重建
    await p2.prepare(NOW, wait=True)
    seed_bars(repo, 2280, start=-2880)  # 后台回补又往前填了两天
    await p2.prepare(NOW, wait=True)  # 第一次看到：先记下，等它停稳
    ticker.now_s += 200
    seed_bars(repo, 1440, start=-4320)  # 还在往前填：重新计时
    await p2.prepare(NOW, wait=True)
    ticker.now_s += 299
    await p2.prepare(NOW, wait=True)
    assert stand.calls == [False]

    ticker.now_s += 2
    await p2.prepare(NOW, wait=True)  # 停稳 5 分钟了：从零重建并换上
    assert stand.calls == [False, True]
    assert p2.pipeline.meta.history_from_ms == T0 - 4320 * MIN
    await p2.prepare(NOW, wait=True)
    assert stand.calls == [False, True]


async def test_bounds_read_failure_does_not_trigger_anything(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    seed_bars(repo, MINUTES)
    p2 = manager(repo, structure_rules, sentinel_cfg, fake, Ticker())
    await p2.prepare(NOW, wait=True)

    def broken(*args: Any) -> Any:
        raise StorageError("读不到")

    monkeypatch.setattr(repo, "bar_1m_bounds", broken)
    await p2.prepare(NOW, wait=True)
    assert p2.pipeline.ready
    assert p2.dvol_days == structure_rules.wave.boosters.dvol_days
    assert p2.sentinel_retention_ms == sentinel_cfg.engine.retention_days * DAY


async def test_shutdown_abandons_a_rebuild_in_flight(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    p2 = manager(repo, structure_rules, sentinel_cfg, fake, Ticker())
    started, stopped = threading.Event(), threading.Event()

    class Slow:
        runner = p2.bootstrap.runner

        def restore(
            self, now_ms: int, *, fresh: bool = False, should_stop: Callable[[], bool]
        ) -> Restored | None:
            started.set()
            while not should_stop():
                time.sleep(0.005)
            stopped.set()
            return None

    p2.bootstrap = Slow()  # type: ignore[assignment]
    await p2.prepare(NOW)  # 不等：重建在线程里跑着
    await asyncio.to_thread(started.wait, 5)
    assert not p2.pipeline.ready

    await asyncio.wait_for(p2.aclose(), 5)  # 停机不等它算完
    assert await asyncio.to_thread(stopped.wait, 5)  # 线程看到停机标志，自己收手了
    await p2.aclose()  # 可重复调用


def test_notify_passes_events_on_and_swallows_whatever_the_queue_throws(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    from .test_p2_runner import event

    got: list[int] = []

    def submit(events: Any) -> int:
        got.append(len(events))
        if len(got) > 1:
            raise RuntimeError("队列坏了")
        return len(events)

    p2 = manager(repo, structure_rules, sentinel_cfg, fake, Ticker(), submit)
    p2.notify([])
    assert got == []
    p2.notify([event("box_breakout:a", T0)])
    p2.notify([event("box_breakout:b", T0), event("box_breakout:c", T0)])  # 抛了也不外泄
    assert got == [1, 2]
    silent = manager(repo, structure_rules, sentinel_cfg, fake, Ticker(), None)
    silent.notify([event("box_breakout:a", T0)])  # 没配推送：什么也不做


# ---------------------------------------------------------------- 评审 L-06：游标之后才补上的缺口
async def test_gap_behind_the_cursor_filled_later_triggers_a_rebuild_once_it_settles(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    """状态准备时库里中间缺一段（回补还没补上），游标越了过去；之后回补把它填上——最早一根

    1m 条没变，但游标之前的条数变多了：计算器只处理游标之后的 K 线，只能从零重建。
    """
    seed_bars(repo, 600)
    seed_bars(repo, MINUTES - 900, start=900)  # 缺 [600, 900) 这 5 小时
    ticker = Ticker()
    p2 = manager(repo, structure_rules, sentinel_cfg, fake, ticker)
    stand = Stand(p2.bootstrap, [])
    p2.bootstrap = stand  # type: ignore[assignment]
    await p2.prepare(NOW, wait=True)
    meta = p2.pipeline.meta
    assert meta is not None
    assert (meta.audit_to_ms, meta.audit_bars) == (T0 + (MINUTES - 1) * MIN, MINUTES - 300)

    await p2.prepare(NOW, wait=True)
    assert stand.calls == [False]  # 什么都没变：不重建

    seed_bars(repo, 300, start=600)  # 后台回补把缺口填上
    ticker.now_s += 301
    await p2.prepare(NOW, wait=True)  # 第一次看到：先记下，等它停稳
    assert stand.calls == [False]
    ticker.now_s += 299
    await p2.prepare(NOW, wait=True)
    assert stand.calls == [False]
    ticker.now_s += 2
    await p2.prepare(NOW, wait=True)  # 停稳 5 分钟：从零重建并换上
    assert stand.calls == [False, True]
    meta = p2.pipeline.meta
    assert meta is not None
    assert meta.audit_bars == MINUTES
    ticker.now_s += 1000
    await p2.prepare(NOW, wait=True)
    assert stand.calls == [False, True]  # 重建之后以新的点数为准，不再反复重建


async def test_new_bars_at_the_tail_never_look_like_a_filled_gap(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    seed_bars(repo, MINUTES)
    ticker = Ticker()
    p2 = manager(repo, structure_rules, sentinel_cfg, fake, ticker)
    stand = Stand(p2.bootstrap, [])
    p2.bootstrap = stand  # type: ignore[assignment]
    await p2.prepare(NOW, wait=True)
    for extra in range(1, 4):  # 正常运行：每轮尾部多几根
        seed_bars(repo, 5, start=MINUTES + (extra - 1) * 5)
        ticker.now_s += 400
        await p2.prepare(NOW + extra * 5 * MIN, wait=True)
    assert stand.calls == [False]
    meta = p2.pipeline.meta
    assert meta is not None
    assert (meta.audit_to_ms, meta.audit_bars) == (T0 + (MINUTES + 14) * MIN, MINUTES + 15)


async def test_bar_count_read_failure_does_not_trigger_anything(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    seed_bars(repo, MINUTES)
    ticker = Ticker()
    p2 = manager(repo, structure_rules, sentinel_cfg, fake, ticker)
    stand = Stand(p2.bootstrap, [])
    p2.bootstrap = stand  # type: ignore[assignment]
    await p2.prepare(NOW, wait=True)

    def broken(*args: Any) -> Any:
        raise StorageError("读不到")

    monkeypatch.setattr(repo, "count_bars_1m", broken)
    ticker.now_s += 1000
    await p2.prepare(NOW, wait=True)
    ticker.now_s += 1000
    await p2.prepare(NOW, wait=True)
    assert stand.calls == [False]
