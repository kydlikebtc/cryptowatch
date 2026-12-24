"""P2 的管家：安排状态重建（失败重试、历史被往前回补后从零重建、停机时放弃）与推送入队。"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from market.domain import OiSnap, Venue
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
from .test_p2_runner import event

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
    submit: Any = None, wall_ms: Callable[[], int] = lambda: NOW, cycle_s: float = 0.0,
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
    return P2Service(
        pipeline, bootstrap, repo, TUNING, submit, monotonic=ticker, wall_ms=wall_ms,
        cycle_s=cycle_s,
    )  # fmt: skip


class Stand:
    """状态准备器的替身：前几次失败 / 空手而归，之后交给真的。"""

    def __init__(
        self, real: Bootstrap, outcomes: list[Any], gate: threading.Event | None = None
    ) -> None:
        """`gate` 给了就等它放行才开始做（模拟还没做完）。"""
        self.runner = real.runner
        self._real = real
        self._outcomes = outcomes
        self._gate = gate
        self.calls: list[bool] = []
        self.targets: list[int] = []

    def restore(
        self, now_ms: int, *, fresh: bool = False, should_stop: Callable[[], bool] = lambda: False
    ) -> Restored | None:
        self.calls.append(fresh)
        self.targets.append(now_ms)
        if self._gate is not None:
            assert self._gate.wait(10)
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

    await p2.prepare(NOW + 599_000, wait=True)
    assert len(stand.calls) == 1  # 还没到重试的时候

    await p2.prepare(NOW + 601_000, wait=True)  # 这次库里「还没有历史」
    assert (len(stand.calls), p2.pipeline.ready) == (2, False)

    await p2.prepare(NOW + 1_202_000, wait=True)
    assert (len(stand.calls), p2.pipeline.ready) == (3, True)
    await p2.prepare(NOW + 1_202_000, wait=True)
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
    got: list[int] = []

    def submit(events: Any) -> int:
        got.append(len(events))
        if len(got) > 1:
            raise RuntimeError("队列坏了")
        return len(events)

    p2 = manager(repo, structure_rules, sentinel_cfg, fake, Ticker(), submit)
    p2.notify([])
    assert got == []
    p2.notify([event("box_breakout:a", NOW)])
    p2.notify([event("box_breakout:b", NOW), event("box_breakout:c", NOW)])  # 抛了也不外泄
    assert got == [1, 2]
    silent = manager(repo, structure_rules, sentinel_cfg, fake, Ticker(), None)
    silent.notify([event("box_breakout:a", NOW)])  # 没配推送：什么也不做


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


BAR = 4 * HOUR
PASSED = NOW // BAR * BAR  # 状态走过的最近一个 4H 收盘


def oi(venue: Venue, ts_ms: int) -> OiSnap:
    return OiSnap(venue, "BTC", ts_ms, 30_000.0, 30_000.0 * 97_000)


async def test_open_interest_that_arrives_after_its_bar_closed_forces_a_rebuild(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    """套单只在 4H 收盘那一步看持仓量：收盘之后才回补到，不从零重建就永远认不出那几笔。"""
    seed_bars(repo, MINUTES + 10)
    p2 = manager(repo, structure_rules, sentinel_cfg, fake, Ticker())
    stand = Stand(p2.bootstrap, [])
    p2.bootstrap = stand  # type: ignore[assignment]
    await p2.prepare(NOW, wait=True)
    p2.note_oi("bybit", [PASSED])
    p2.note_oi("okx", [PASSED - BAR])
    for minute in (1, 2, 3):
        await p2.prepare(NOW + minute * MIN, wait=True)
    assert stand.calls == [False, True]  # 几家一起重建一次


@pytest.mark.parametrize(
    ("venue", "ts_ms"),
    [
        ("bybit", PASSED + BAR),  # 那根还没收盘，轮到时自然用得上
        ("bybit", PASSED - 2 * HOUR),  # 不在任何 4H 边界的容差里，计算用不到
        ("bybit", PASSED + 5 * MIN),  # 只取不晚于边界的点
        ("binance_coinm", PASSED),  # 不参与套单的场所
    ],
)
async def test_open_interest_the_state_has_not_used_yet_changes_nothing(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs,
    venue: Venue, ts_ms: int,
) -> None:  # fmt: skip
    seed_bars(repo, MINUTES + 10)
    p2 = manager(repo, structure_rules, sentinel_cfg, fake, Ticker())
    stand = Stand(p2.bootstrap, [])
    p2.bootstrap = stand  # type: ignore[assignment]
    await p2.prepare(NOW, wait=True)
    p2.note_oi(venue, [ts_ms])
    await p2.prepare(NOW + MIN, wait=True)
    assert stand.calls == [False]


async def test_a_close_that_already_had_open_interest_is_not_late(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    """主周期很长时，实时点稀，回补总能在收盘附近再添一个点：那一步当时有数可用，不必重来。"""
    seed_bars(repo, MINUTES + 10)
    p2 = manager(repo, structure_rules, sentinel_cfg, fake, Ticker())
    stand = Stand(p2.bootstrap, [])
    p2.bootstrap = stand  # type: ignore[assignment]
    await p2.prepare(NOW, wait=True)
    repo.insert_oi([oi("bybit", PASSED - 4 * MIN), oi("bybit", PASSED), oi("okx", PASSED)])
    p2.note_oi("bybit", [PASSED])
    await p2.prepare(NOW + MIN, wait=True)
    assert stand.calls == [False]
    p2.note_oi("okx", [PASSED])  # 这一家当时什么都没有
    await p2.prepare(NOW + 2 * MIN, wait=True)
    assert stand.calls == [False, True]


async def test_open_interest_filled_before_a_restart_catches_up_first_then_rebuilds(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    """重启时状态还没装上：和库里那份比。先补算（好补上错过的整点），再从零重建。"""
    seed_bars(repo, MINUTES + 10)
    before = manager(repo, structure_rules, sentinel_cfg, fake, Ticker())
    before.note_oi("bybit", [PASSED])  # 全新的库，没有状态可比
    await before.prepare(NOW, wait=True)
    before.pipeline.run(P2Inputs(NOW, 97_000.0))

    p2 = manager(repo, structure_rules, sentinel_cfg, fake, Ticker())
    stand = Stand(p2.bootstrap, [])
    p2.bootstrap = stand  # type: ignore[assignment]
    p2.note_oi("bybit", [PASSED])
    for minute in (1, 2, 3):
        await p2.prepare(NOW + minute * MIN, wait=True)
    assert stand.calls == [False, True]


async def test_open_interest_filled_while_a_restore_is_running_is_not_forgotten(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    """正在做的那次重建可能已经读完持仓量了：做完之后再来一次。"""
    seed_bars(repo, MINUTES + 10)
    p2 = manager(repo, structure_rules, sentinel_cfg, fake, Ticker())
    gate = threading.Event()
    stand = Stand(p2.bootstrap, [], gate)
    p2.bootstrap = stand  # type: ignore[assignment]
    await p2.prepare(NOW)
    p2.note_oi("bybit", [PASSED])
    gate.set()
    for minute in (1, 2, 3):
        await p2.prepare(NOW + minute * MIN, wait=True)
    assert stand.calls == [False, True]


async def test_a_failed_rebuild_for_late_open_interest_is_retried_after_a_pause(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    seed_bars(repo, MINUTES + 10)
    ticker = Ticker()
    p2 = manager(repo, structure_rules, sentinel_cfg, fake, ticker)
    await p2.prepare(NOW, wait=True)
    stand = Stand(p2.bootstrap, [StorageError("库被锁住了")])
    p2.bootstrap = stand  # type: ignore[assignment]
    p2.note_oi("bybit", [PASSED])
    await p2.prepare(NOW + MIN, wait=True)
    await p2.prepare(NOW + 2 * MIN, wait=True)
    assert (stand.calls, p2.pipeline.ready) == ([True], True)  # 旧状态照常用，不连着重试
    for minute in range(3, 13):  # 一轮接一轮地跑到该重试的时候
        seed_bars(repo, 1, start=MINUTES + 10 + minute)
        await p2.prepare(NOW + minute * MIN, wait=True)
        p2.pipeline.run(P2Inputs(NOW + minute * MIN, 97_000.0))
    assert stand.calls == [True, True]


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
        seed_bars(repo, 3, start=MINUTES + (extra - 1) * 3)
        ticker.now_s += 400
        await p2.prepare(NOW + extra * 3 * MIN, wait=True)
        p2.pipeline.run(P2Inputs(NOW + extra * 3 * MIN, 97_000.0))
    assert stand.calls == [False]
    meta = p2.pipeline.meta
    assert meta is not None
    assert (meta.audit_to_ms, meta.audit_bars) == (T0 + (MINUTES + 8) * MIN, MINUTES + 9)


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
