"""断档之后（主机休眠、断网）：线上每一轮照常出块，错过的那一段在后台从断档之前逐步补算。"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import pytest

from contract import SentinelEvent, samples
from market.domain import SourceHealth
from market.domain_p2 import CalcStateRecord
from market.rules.structure_model import StructureRules
from market.runtime.p2.bootstrap import Restored
from market.runtime.p2.pipeline import P2Inputs, P2Result
from market.runtime.p2.snapshot import carry_live
from market.runtime.p2.states import load_meta, load_states
from market.sentinel.rules.data_health import data_health
from market.sentinel.types import DataKind, EngineCfg, Snapshot
from market.storage import StorageError
from market.storage.repo import MarketRepo

from .p2_fakes import HOUR, MIN, FakeCalcs, seed_bars
from .test_p2_runner import event
from .test_p2_service import MINUTES, NOW, PASSED, TUNING, Stand, Ticker, manager

BLOCKS = {"range", "pivots", "sentinels"}
STEP = TUNING.p2_step_min
WAIT = TUNING.p2_refill_wait_min


class Rig:
    """一个常驻的 P2：一轮就是 `prepare` 加 `run`；回补由 `busy` 控制跑没跑完。"""

    def __init__(
        self, repo: MarketRepo, rules: StructureRules, cfg: EngineCfg, fake: FakeCalcs,
        *, gate: threading.Event | None = None, cycle_s: float = 0.0,
    ) -> None:  # fmt: skip
        self.now_ms = NOW
        self.pushed: list[str] = []
        self.asked: list[int] = []
        self.busy = False
        self._parts = (repo, rules, cfg, fake)
        self._repo, self._version = repo, rules.rule_version
        self.ticker = Ticker()
        self.p2 = manager(
            repo, rules, cfg, fake, self.ticker, self._submit, lambda: self.now_ms, cycle_s
        )
        self.stand = Stand(self.p2.bootstrap, [], gate)
        self.p2.bootstrap = self.stand  # type: ignore[assignment]
        self.p2.hold = lambda: self.busy
        self.p2.refill = lambda: self.asked.append(self.now_ms)

    def _submit(self, events: Sequence[SentinelEvent]) -> int:
        self.pushed.extend(item.dedup_key for item in events)
        return len(events)

    def reborn(self) -> Rig:
        """进程重启：同一个库，其余全新。"""
        again = Rig(*self._parts)
        again.now_ms = self.now_ms
        return again

    @property
    def ledger_ms(self) -> int:
        """库里那份状态走到的时刻。"""
        meta = load_meta(self._repo, self._version)
        assert meta is not None
        return meta.stepped_ms

    async def round(self, now_ms: int, *, wait: bool = False) -> P2Result:
        """跑一轮；`wait` 时等这一轮启动的重建做完（不收下）。"""
        self.now_ms = now_ms
        await self.p2.prepare(now_ms)
        result = self.p2.pipeline.run(P2Inputs(now_ms, 97_000.0))
        if wait:
            await self.rest()
        return result

    async def rest(self) -> None:
        if self.p2._task is not None:
            await asyncio.wait([self.p2._task])

    async def start(self) -> None:
        """启动：准备好状态并跑完第一轮。"""
        await self.p2.prepare(NOW, wait=True)
        await self.round(NOW)


@pytest.fixture
def rig(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> Rig:
    seed_bars(repo, MINUTES)
    return Rig(repo, structure_rules, sentinel_cfg, fake)


def said(caplog: pytest.LogCaptureFixture, name: str) -> list[dict[str, Any]]:
    return [vars(record)["ctx"] for record in caplog.records if record.message == name]


# ---------------------------------------------------------------- 醒来
async def test_waking_up_keeps_publishing_and_fills_in_the_gap_behind_the_scenes(
    rig: Rig, repo: MarketRepo, caplog: pytest.LogCaptureFixture
) -> None:
    """睡了 3 小时：醒来第一轮就出块；库里那份停在睡前，等 K 线补上再逐步走过来，换掉线上那份。"""
    await rig.start()
    caplog.set_level("INFO")
    caplog.clear()
    woke = NOW + 180 * MIN
    first = await rig.round(woke)  # 网络还没恢复，库里最新一根还是睡前的
    assert (set(first.blocks), first.catching_up) == (BLOCKS, True)
    assert (rig.asked, rig.stand.calls, rig.ledger_ms) == ([], [False], NOW)

    seed_bars(repo, 180, start=MINUTES)
    second = await rig.round(woke + MIN, wait=True)
    assert (set(second.blocks), second.catching_up) == (BLOCKS, True)
    assert (rig.asked, rig.stand.calls) == ([woke + MIN], [False, False])
    (done,) = said(caplog, "p2_restore_done")
    assert (done["mode"], done["steps"]) == ("catchup", 180 // STEP + 1)

    third = await rig.round(woke + 2 * MIN)
    assert (set(third.blocks), third.catching_up) == (BLOCKS, False)
    assert rig.ledger_ms == woke + 2 * MIN
    await rig.round(woke + 3 * MIN)
    assert (len(rig.asked), len(rig.stand.calls)) == (1, 2)  # 只补一次
    assert len(said(caplog, "p2_ledger_frozen")) == 1


async def test_catching_up_waits_for_one_more_backfill(rig: Rig, repo: MarketRepo) -> None:
    """持仓量等历史靠后台回补：K 线到了眼前才叫它跑，只叫一次，跑完再补算；线上不等。"""
    await rig.start()
    seed_bars(repo, 190, start=MINUTES)
    woke, rig.busy = NOW + 180 * MIN, True
    for minute in range(4):
        result = await rig.round(woke + minute * MIN)
        assert (set(result.blocks), rig.asked) == (BLOCKS, [woke])
        assert rig.stand.calls == [False]
    rig.busy = False
    await rig.round(woke + 4 * MIN, wait=True)
    assert rig.stand.targets[1:] == [woke + 4 * MIN]


async def test_a_backfill_that_drags_on_is_not_waited_for_forever(
    rig: Rig, repo: MarketRepo
) -> None:
    """有一家交易所连不上，一遍回补要拖很久：等到头就用手上的数据补算。"""
    await rig.start()
    seed_bars(repo, 200, start=MINUTES)
    woke, rig.busy = NOW + 180 * MIN, True
    for minute in range(WAIT):
        await rig.round(woke + minute * MIN)
        assert rig.stand.calls == [False]
    await rig.round(woke + WAIT * MIN, wait=True)
    assert rig.stand.targets[1:] == [woke + WAIT * MIN]
    result = await rig.round(woke + (WAIT + 1) * MIN)
    assert (result.catching_up, rig.ledger_ms) == (False, woke + (WAIT + 1) * MIN)


# ---------------------------------------------------------------- 合着盖子的一夜
@pytest.mark.parametrize("trouble", ["none", "one_exchange_hangs", "offline"])
async def test_every_short_wake_of_a_closed_laptop_gets_results(
    rig: Rig, repo: MarketRepo, trouble: str
) -> None:
    """合着盖子每 13 分钟只醒几秒、只跑一轮：每一轮都出块，与网络、回补的情况无关。"""
    await rig.start()
    rig.busy = trouble == "one_exchange_hangs"
    wakes = 12
    for wake in range(1, wakes + 1):
        if trouble != "offline":
            seed_bars(repo, 13, start=MINUTES + (wake - 1) * 13)
        result = await rig.round(NOW + wake * 13 * MIN, wait=True)
        assert (wake, set(result.blocks)) == (wake, BLOCKS)
    behind_ms = NOW + wakes * 13 * MIN - rig.ledger_ms
    if trouble == "offline":
        assert (rig.asked, rig.ledger_ms) == ([], NOW)  # 没有新数据，账本原地不动
    else:
        assert behind_ms <= 3 * 13 * MIN + STEP * MIN  # 隔两三次醒来就跟上一截


async def test_the_ledger_only_goes_as_far_as_the_backfill_has_covered(
    rig: Rig, repo: MarketRepo
) -> None:
    """叫过回补之后又睡了一觉：第二觉那段的持仓量还没补，先只补算到第一次醒来。

    一路走到现在的话，途中 4H 收盘那一步拿不到持仓量，晚到之后只好整个从零重建。
    """
    await rig.start()
    seed_bars(repo, 60, start=MINUTES)
    first, second = NOW + 20 * MIN, NOW + 40 * MIN
    rig.busy = True
    await rig.round(first)
    await rig.round(first + MIN)
    rig.busy = False
    await rig.round(second, wait=True)
    assert rig.stand.targets[1:] == [first + MIN]
    await rig.round(second + MIN, wait=True)  # 换上了，但离现在还有一截：再来一遍
    assert rig.asked == [first, second + MIN]
    assert rig.stand.targets[2:] == [second + MIN]
    result = await rig.round(second + 2 * MIN)
    assert not result.catching_up


# ---------------------------------------------------------------- 断网、慢、长周期
async def test_a_network_outage_is_caught_up_step_by_step_too(
    rig: Rig, repo: MarketRepo, caplog: pytest.LogCaptureFixture
) -> None:
    """没有睡，只是连不上交易所 40 分钟：线上照常出块，恢复后从断网之前逐步补算。"""
    await rig.start()
    for minute in range(1, 41):
        result = await rig.round(NOW + minute * MIN)
        assert set(result.blocks) == BLOCKS
    frozen_ms = rig.ledger_ms
    assert frozen_ms <= NOW + (TUNING.p2_price_fresh_min + 1) * MIN
    assert (result.catching_up, rig.asked) == (True, [])
    seed_bars(repo, 45, start=MINUTES)
    caplog.clear()
    with caplog.at_level("INFO"):
        await rig.round(NOW + 41 * MIN, wait=True)
    (begun,) = said(caplog, "p2_restore_started")
    assert (begun["mode"], begun["from_ms"]) == ("catchup", frozen_ms + 1)
    result = await rig.round(NOW + 42 * MIN)
    assert not result.catching_up


@pytest.mark.parametrize(("cycle_s", "frozen"), [(60, True), (600, False)])
async def test_a_long_main_cycle_is_not_mistaken_for_sleep(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs,
    cycle_s: float, frozen: bool,
) -> None:  # fmt: skip
    """主周期配成 10 分钟时，相邻两轮本来就隔这么久。"""
    seed_bars(repo, MINUTES + 60)
    rig = Rig(repo, structure_rules, sentinel_cfg, fake, cycle_s=cycle_s)
    await rig.start()
    result = await rig.round(NOW + 30 * MIN)
    assert (result.catching_up, bool(rig.asked)) == (frozen, frozen)


@pytest.mark.parametrize(("cycle_s", "gap"), [(60, True), (600, False)])
async def test_one_failed_request_on_a_long_cycle_is_not_a_gap(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs,
    cycle_s: float, gap: bool,
) -> None:  # fmt: skip
    """主周期 10 分钟、有一轮 K 线没取到：最新一根自然旧了十几分钟。"""
    seed_bars(repo, MINUTES)
    rig = Rig(repo, structure_rules, sentinel_cfg, fake, cycle_s=cycle_s)
    await rig.start()
    result = await rig.round(NOW + 12 * MIN)
    assert result.catching_up is gap


async def test_starting_up_without_a_network_waits_for_the_bars(rig: Rig, repo: MarketRepo) -> None:
    """停机 3 小时后启动，网络过几分钟才通：先拿停机前的状态出块，K 线到了再逐步补算停机那一段。"""
    await rig.start()
    again, woke = rig.reborn(), NOW + 180 * MIN
    await again.round(woke, wait=True)
    result = await again.round(woke + MIN)
    assert (set(result.blocks), result.catching_up) == (BLOCKS, True)
    assert (again.stand.targets, again.ledger_ms) == ([rig.ledger_ms], rig.ledger_ms)
    seed_bars(repo, 190, start=MINUTES)
    await again.round(woke + 3 * MIN, wait=True)
    result = await again.round(woke + 4 * MIN)
    assert (again.stand.targets[1:], result.catching_up) == ([woke + 3 * MIN], False)


async def test_states_older_than_every_bar_are_not_what_to_start_from(
    rig: Rig, repo: MarketRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """停用了大半年、老 K 线早已清掉：睡前那一刻之前什么也没有，停在那里就一直没有块。"""
    await rig.start()
    again, woke = rig.reborn(), NOW + 180 * MIN
    first_ms = rig.ledger_ms + HOUR
    monkeypatch.setattr(repo, "bar_1m_bounds", lambda *_: (first_ms, first_ms + HOUR))
    await again.round(woke, wait=True)
    assert again.stand.targets == [woke]
    assert set((await again.round(woke + MIN)).blocks) == BLOCKS


async def test_a_slow_round_is_not_a_gap(rig: Rig, repo: MarketRepo) -> None:
    await rig.start()
    seed_bars(repo, 10, start=MINUTES)
    result = await rig.round(NOW + TUNING.p2_pause_min * MIN)
    assert (result.catching_up, rig.ledger_ms) == (False, NOW + TUNING.p2_pause_min * MIN)


async def test_unreadable_bars_count_as_a_gap_not_as_a_crash(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await rig.start()

    def broken(*args: Any) -> Any:
        raise StorageError("读不到")

    monkeypatch.setattr(rig.p2.store, "bar_1m_bounds", broken)
    result = await rig.round(NOW + MIN)
    assert (set(result.blocks), result.catching_up, rig.asked) == (BLOCKS, True, [])


async def test_a_failed_catch_up_is_retried_after_a_pause(rig: Rig, repo: MarketRepo) -> None:
    await rig.start()
    seed_bars(repo, 200, start=MINUTES)
    rig.p2.bootstrap = stand = Stand(rig.stand._real, [StorageError("库被锁住了")])  # type: ignore[assignment]
    woke = NOW + 180 * MIN
    for minute in range(3):
        result = await rig.round(woke + minute * MIN, wait=True)
        assert set(result.blocks) == BLOCKS
    assert (stand.calls, rig.ledger_ms) == ([False], NOW)  # 旧状态照常用，不连着重试
    later = woke + MIN + int(TUNING.p2_rebuild_retry_s) * 1000  # 按墙上时钟：单调时钟睡着时不走
    await rig.round(later, wait=True)
    result = await rig.round(later + MIN)
    assert (stand.calls, result.catching_up) == ([False, False], False)


async def test_setting_the_clock_back_does_not_put_off_the_retry(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    """失败后等着重试时对时把钟拨回去一天：最多还是等一个停顿，不能多等一天。"""
    seed_bars(repo, MINUTES)
    rig = Rig(repo, structure_rules, sentinel_cfg, fake)
    rig.p2.bootstrap = stand = Stand(rig.stand._real, [StorageError("库被锁住了")])  # type: ignore[assignment]
    await rig.round(NOW + 24 * HOUR, wait=True)
    await rig.round(NOW + 24 * HOUR + MIN, wait=True)
    assert len(stand.calls) == 1
    await rig.round(NOW, wait=True)
    assert len(stand.calls) == 2
    assert set((await rig.round(NOW + MIN)).blocks) == BLOCKS


# ---------------------------------------------------------------- 睡着时重建正做到一半
@pytest.mark.parametrize("finished_first", [True, False])
async def test_the_first_restore_interrupted_by_sleep_is_brought_up_to_date(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs,
    finished_first: bool,
) -> None:  # fmt: skip
    """启动时的准备只走到睡前，无论醒来前后做完，换上就能出块，然后再补到现在。"""
    seed_bars(repo, MINUTES + 190)
    gate = threading.Event()
    rig = Rig(repo, structure_rules, sentinel_cfg, fake, gate=gate)
    assert rig.p2.pipeline.walked_ms is None
    result = await rig.round(NOW)
    assert set(result.skipped) == BLOCKS
    woke = NOW + 180 * MIN
    if not finished_first:
        assert set((await rig.round(woke)).skipped) == BLOCKS
    gate.set()
    await rig.rest()
    result = await rig.round(woke + MIN, wait=True)
    assert (set(result.blocks), result.catching_up) == (BLOCKS, True)
    result = await rig.round(woke + 2 * MIN)
    assert (result.catching_up, rig.stand.calls) == (False, [False, False])


async def test_a_rebuild_from_scratch_interrupted_by_sleep_never_stops_the_blocks(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    seed_bars(repo, MINUTES + 190)
    gate = threading.Event()
    gate.set()
    rig = Rig(repo, structure_rules, sentinel_cfg, fake, gate=gate)
    await rig.start()
    gate.clear()
    rig.p2.note_oi("bybit", [PASSED])
    await rig.round(NOW + MIN)
    woke = NOW + 180 * MIN
    for minute in range(3):
        result = await rig.round(woke + minute * MIN)
        assert (set(result.blocks), result.catching_up) == (BLOCKS, True)
    gate.set()
    await rig.rest()
    await rig.round(woke + 3 * MIN, wait=True)
    result = await rig.round(woke + 4 * MIN)
    assert (result.catching_up, rig.stand.calls) == (False, [False, True, False])


# ---------------------------------------------------------------- 换上时的「上一轮」
async def test_swapping_states_keeps_what_only_live_rounds_know(rig: Rig, repo: MarketRepo) -> None:
    """补算走不出基差、期权、健康：换上之后这几样仍与线上最近一轮比，否则该报的会漏掉。"""
    await rig.start()
    seed_bars(repo, 190, start=MINUTES)
    woke = NOW + 180 * MIN
    health = (SourceHealth("okx.rest", ok=False, last_ok_ms=woke - 6 * MIN),)
    derivatives, options = samples.build_derivatives_block(), samples.build_options_block()
    await rig.p2.prepare(woke)
    rig.p2.pipeline.run(
        P2Inputs(woke, 97_000.0, derivatives=derivatives, options=options, health=health)
    )
    await rig.rest()
    await rig.p2.prepare(woke + MIN)
    prev = rig.p2.pipeline._prev
    assert prev is not None
    assert (prev.derivatives, prev.options, prev.health) == (derivatives, options, health)
    assert prev.available >= {"structure", "basis", "options", "health"}
    assert (prev.ts_ms, rig.p2.pipeline.frozen) == (woke, False)


def test_a_source_that_was_already_down_is_not_reported_again_after_a_swap(
    sentinel_cfg: EngineCfg,
) -> None:
    down = (SourceHealth("okx.rest", ok=False, last_ok_ms=NOW - 6 * MIN),)
    has: frozenset[DataKind] = frozenset({"health"})
    live = Snapshot(NOW, "BTC", None, has, health=down)
    walked = Snapshot(NOW - 14 * MIN, "BTC", None, frozenset({"structure"}))
    now = Snapshot(NOW + MIN, "BTC", None, has, health=down)
    cfg = sentinel_cfg.rules["data_health"]
    assert len(data_health(now, walked, cfg)) == 1
    assert data_health(now, carry_live(walked, live), cfg) == []
    assert carry_live(walked, None) is walked
    assert carry_live(None, live) is None


def test_the_starting_point_of_an_outage_survives_a_swap(sentinel_cfg: EngineCfg) -> None:
    """刚醒来就换上补算的状态：中断从哪算起跟着健康一起沿用，不然当场又按墙钟报出来。"""
    down = (SourceHealth("okx.rest", ok=False, last_ok_ms=NOW - 8 * HOUR),)
    has: frozenset[DataKind] = frozenset({"health"})
    live = Snapshot(NOW, "BTC", None, has, health=down, health_since_ms=NOW - 5 * MIN)
    walked = Snapshot(NOW - 14 * MIN, "BTC", None, frozenset({"structure"}))
    swapped = carry_live(walked, live)
    assert swapped is not None
    assert swapped.health_since_ms == NOW - 5 * MIN
    now = replace(live, ts_ms=NOW + MIN)
    assert len(data_health(now, swapped, sentinel_cfg.rules["data_health"])) == 1


async def test_restored_states_are_on_disk_before_the_next_round_runs(rig: Rig) -> None:
    """从零重建要几十秒：换上就写库，别等跑完一轮，免得这中间睡着或重启又白做。"""
    await rig.p2.prepare(NOW, wait=True)
    assert rig.ledger_ms == NOW // (STEP * MIN) * (STEP * MIN)


async def test_a_swap_leaves_nothing_of_the_old_states_behind(
    rig: Rig, repo: MarketRepo, structure_rules: StructureRules
) -> None:
    await rig.start()
    repo.save_calc_state(CalcStateRecord("traps:gone", "v1", NOW, "{}", NOW))
    rig.p2.note_oi("bybit", [PASSED])
    await rig.round(NOW + MIN, wait=True)
    await rig.round(NOW + 2 * MIN)
    assert rig.stand.calls == [False, True]
    assert repo.load_calc_state("traps:gone") is None
    assert load_states(repo, structure_rules) is not None


# ---------------------------------------------------------------- 推送
async def test_events_that_got_old_while_the_machine_slept_are_not_pushed(
    rig: Rig, repo: MarketRepo, caplog: pytest.LogCaptureFixture
) -> None:
    """补算刚做完就又睡了 3 小时：那时的「刚发生」醒来已经是旧闻，只留在页面上。"""
    old, recent = event("box_breakout:old", NOW), event("box_breakout:new", NOW + 170 * MIN)
    repo.insert_sentinel_events([old, recent])

    class Noisy(Stand):
        def restore(self, *args: Any, **kwargs: Any) -> Restored | None:
            restored = super().restore(*args, **kwargs)
            assert restored is not None
            return replace(restored, events=(old, recent) if len(self.calls) == 1 else ())

    rig.p2.bootstrap = Noisy(rig.stand._real, [])  # type: ignore[assignment]
    await rig.p2.prepare(NOW)
    await rig.rest()
    rig.now_ms = NOW + 180 * MIN
    with caplog.at_level("WARNING"):
        await rig.p2.prepare(rig.now_ms)
    assert rig.pushed == ["box_breakout:new"]
    assert repo.backfilled_event_ids([old.id, recent.id]) == {old.id}
    assert "notify_skipped_old" in caplog.text


@pytest.mark.parametrize("with_channel", [True, False])
async def test_the_same_thing_seen_by_the_live_round_and_the_catch_up_is_told_once(
    rig: Rig, repo: MarketRepo, with_channel: bool
) -> None:
    """补算与线上那一轮同时在跑，前后脚认出同一次破位：只推线上那条；没配推送也照样标记。"""
    walked, live = event("box_breakout:x", NOW - 2 * MIN), event("box_breakout:x", NOW)
    repo.insert_sentinel_events([walked, live])
    if not with_channel:
        rig.p2.submit = None
    rig.p2.notify([live])
    rig.p2.notify([walked], walked=True)
    assert rig.pushed == (["box_breakout:x"] if with_channel else [])
    assert repo.backfilled_event_ids([walked.id, live.id]) == {walked.id}


async def test_what_the_live_round_saw_is_told_even_if_it_slept_half_way(
    rig: Rig, repo: MarketRepo
) -> None:
    """线上那一轮取完时刻就合了盖子，3 小时后才接着算完：它认出的破位以后不会再认一次，必须推。"""
    seen = event("box_breakout:x", NOW)
    repo.insert_sentinel_events([seen])
    rig.now_ms = NOW + 180 * MIN
    rig.p2.notify([seen])
    assert rig.pushed == ["box_breakout:x"]
    assert repo.backfilled_event_ids([seen.id]) == frozenset()


# ---------------------------------------------------------------- 持仓量晚到与断档
async def test_late_open_interest_is_on_disk_before_the_next_round(
    rig: Rig, repo: MarketRepo, structure_rules: StructureRules
) -> None:
    """补进持仓量的同一轮就重启：下次回补不会再报「刚写进」，记号必须已经在库里。"""
    await rig.start()
    rig.p2.note_oi("bybit", [PASSED])
    meta = load_meta(repo, structure_rules.rule_version)
    assert meta is not None
    assert meta.oi_late


async def test_live_traps_are_not_recorded_until_the_owed_rebuild_is_done(
    rig: Rig, repo: MarketRepo
) -> None:
    """页面照常显示；只是整点值先空着，重建好了再写，免得错的读数永久留下。"""
    await rig.start()
    seed_bars(repo, 10, start=MINUTES)
    rig.p2.note_oi("bybit", [PASSED])
    owing = await rig.round(NOW + MIN, wait=True)
    assert (set(owing.blocks), rig.stand.calls) == (BLOCKS, [False, True])
    assert owing.step is not None
    assert (owing.step.traps, owing.step.failed) == (None, ("traps",))
    done = await rig.round(NOW + 2 * MIN)
    assert done.step is not None
    assert (done.step.traps is not None, done.step.failed) == (True, ())


async def test_a_rebuild_for_late_open_interest_survives_sleep_and_restart(
    rig: Rig, repo: MarketRepo
) -> None:
    """正在重建时进程没了：下次启动先补算、再重建；重建好了就不再重复。"""
    seed_bars(repo, 60, start=MINUTES)
    await rig.start()
    rig.p2.note_oi("bybit", [PASSED])
    await rig.round(NOW + MIN, wait=True)
    assert rig.stand.calls == [False, True]  # 做完了，还没来得及换上

    again = rig.reborn()
    for minute in (2, 3, 4):
        await again.round(NOW + minute * MIN, wait=True)
    assert again.stand.calls == [False, True]
    result = await again.round(NOW + 20 * MIN, wait=True)  # 换上就写了库：睡一觉也不必再来
    assert result.catching_up
    await again.round(NOW + 21 * MIN)
    assert again.stand.calls == [False, True, False]

    last = again.reborn()
    for minute in (22, 23, 24):
        await last.round(NOW + minute * MIN, wait=True)
    assert last.stand.calls == [False]


async def test_open_interest_behind_the_ledger_is_remembered_while_catching_up(
    rig: Rig, repo: MarketRepo
) -> None:
    """等着补算的时候，更早那次收盘的持仓量到了，接着进程重启：库里那份得带着这个记号。"""
    await rig.start()
    await rig.round(NOW + 180 * MIN)
    rig.p2.note_oi("okx", [PASSED])
    await rig.round(NOW + 181 * MIN, wait=True)
    assert rig.stand.calls == [False]  # 先补算再从零重建：反过来的话，错过的整点就跳过去了

    seed_bars(repo, 190, start=MINUTES)
    again = rig.reborn()
    for minute in (182, 183, 184):
        await again.round(NOW + minute * MIN, wait=True)
    assert again.stand.calls == [False, True]


async def test_open_interest_inside_the_gap_is_simply_used_by_the_catch_up(
    rig: Rig, repo: MarketRepo
) -> None:
    """睡着时错过的 4H 收盘，回补赶在补算之前就写好了：不算晚到。"""
    await rig.start()
    seed_bars(repo, 260, start=MINUTES)
    woke, rig.busy = NOW + 4 * HOUR, True
    await rig.round(woke)
    rig.p2.note_oi("okx", [PASSED + 4 * HOUR])
    rig.busy = False
    for minute in (1, 2, 3):
        await rig.round(woke + minute * MIN, wait=True)
    assert rig.stand.calls == [False, False]
