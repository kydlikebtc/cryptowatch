"""拐点盘面接进运行时：线上与重建逐值相同、只读确认时刻之前、算不出不拖累拐点块。"""

from __future__ import annotations

import io
import json
import logging
from dataclasses import replace
from typing import Any, cast

import pytest

from contract import PivotContext, PivotPoint, PivotsBlock
from market.rules.structure_model import StructureRules
from market.runtime.history_replay import ReplayWindow, run_history_replay
from market.runtime.p2.bootstrap import history_params
from market.runtime.p2.history import load_history
from market.runtime.p2.pipeline import P2Inputs, P2Pipeline
from market.runtime.p2.pivot_contexts import LIVE_SETTLE_MS, PivotContexts
from market.runtime.tuning import Tuning
from market.sentinel.types import EngineCfg, Snapshot
from market.storage import StorageError
from market.storage.repo import MarketRepo, open_repo

from .conftest import Relay
from .p2_fakes import DAY, HOUR, MIN, T0, FakeCalcs, bar_1m, seed_bars
from .pivot_world import (
    LIQ_VENUES,
    OI_VENUES,
    Arrivals,
    liq_bucket,
    live_pipeline,
    oi_snap,
    rebuild,
    seed_rest,
)

START = T0 + 8 * DAY  # 历史先铺 8 天：4H 级别够 30 根可比，费率从更早就有
CLOSES = (START + 4 * HOUR, START + 8 * HOUR, START + 12 * HOUR)
END = CLOSES[-1] + 20 * MIN


def seeded(repo: MarketRepo, until_ms: int = START) -> None:
    seed_bars(repo, (until_ms - T0) // MIN)
    seed_rest(repo, until_ms)


def points(block: PivotsBlock | None, level: str = "small") -> tuple[PivotPoint, ...]:
    assert block is not None
    return next(lv.confirmed for lv in block.levels if lv.level == level)


class Live:
    """线上过程：库里先有 8 天历史，之后数据陆续到、每分钟一轮。"""

    def __init__(
        self, repo: MarketRepo, rules: StructureRules, cfg: EngineCfg, fake: FakeCalcs
    ) -> None:
        self.repo, self.rules, self.cfg = repo, rules, cfg
        seeded(repo)
        self.arrivals = Arrivals(repo, START)
        self.pipeline = live_pipeline(repo, rules, cfg, fake)
        self.pipeline.adopt(rebuild(repo, rules, cfg, START))

    def round(self, now_ms: int) -> PivotsBlock:
        self.arrivals.until(now_ms)
        result = self.pipeline.run(P2Inputs(now_ms, 97_000.0))
        assert result.failed == ()
        block = result.blocks["pivots"]
        assert isinstance(block, PivotsBlock)
        return block

    def around(self, close_ms: int) -> dict[int, PivotsBlock]:
        """收盘前后各轮发布的块：收盘后第 5 秒起每分钟一轮，直到落定之后。"""
        ticks = range(close_ms - 2 * MIN + 5_000, close_ms + LIVE_SETTLE_MS + 3 * MIN, MIN)
        return {now_ms - close_ms: self.round(now_ms) for now_ms in ticks}


@pytest.fixture
def live(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> Live:
    return Live(repo, structure_rules, sentinel_cfg, fake)


def test_live_and_rebuilt_contexts_are_identical(live: Live) -> None:
    """数据按真实的到达时刻陆续落库（现货晚一轮、强平事后修订），落定之后与从零重建逐值相同。"""
    seen = {close_ms: live.around(close_ms) for close_ms in CLOSES}
    final = live.round(END)
    rebuilt = rebuild(live.repo, live.rules, live.cfg, END).prev

    assert rebuilt is not None
    assert final == rebuilt.pivots
    confirmed = {p.confirmed_ms for p in points(final)} & set(CLOSES)
    assert confirmed, "线上这段里要真的确认过拐点，否则什么也没证明"
    for point in points(final):
        assert point.context is not None
        assert None not in point.context.model_dump().values(), "七项都要有值"
    for close_ms in confirmed:
        at = {ms: next(p.context for p in points(b) if p.confirmed_ms == close_ms)
              for ms, b in seen[close_ms].items() if ms > 0}  # fmt: skip
        first, last = at[5_000], at[max(at)]
        assert first is not None
        assert first != last, "确认那一轮现货与强平还没到齐：之后几轮要跟着补上"
        assert last == next(p.context for p in points(final) if p.confirmed_ms == close_ms)


def test_restart_does_not_change_what_was_shown(live: Live) -> None:
    for close_ms in CLOSES:
        live.around(close_ms)
    before = live.round(END)
    again = rebuild(live.repo, live.rules, live.cfg, END + MIN, fresh=False)  # 从库里的状态补算
    assert again.mode == "catchup"
    assert again.prev is not None
    assert again.prev.pivots == before


def test_history_replay_writes_the_same_contexts(live: Live) -> None:
    for close_ms in CLOSES:
        live.around(close_ms)
    final = live.round(END)
    out = io.StringIO()
    run_history_replay(
        live.repo, FakeCalcs(live.rules).calcs(), live.rules, live.cfg, "BTC",
        ReplayWindow(START, END, 15), Tuning(), out,
    )  # fmt: skip
    rows = [json.loads(line) for line in out.getvalue().splitlines()]
    written = {
        row["confirmed_ms"]: row["context"]
        for row in rows if row["type"] == "pivot" and row["level"] == "small"
    }  # fmt: skip
    ours = {
        p.confirmed_ms: None if p.context is None else p.context.model_dump()
        for p in points(final) if p.confirmed_ms >= START
    }  # fmt: skip
    assert ours
    assert {ms: written[ms] for ms in ours} == ours


async def test_the_assembled_service_publishes_contexts(
    make: Any, repo: MarketRepo, fake: FakeCalcs, relay: Relay
) -> None:
    """装配出来的主循环真的接上了：重建与线上两个执行器都补，发布出去的块里带着。"""
    service = make(repo, fake)
    assert (await service.run_cycle()).ok
    block = PivotsBlock.model_validate(relay.last("pivots")["payload"])
    latest = points(block)[-1].context
    assert latest is not None
    assert latest.perp_net_btc is not None
    assert latest.liq_long_usd_m is None  # 库里没有强平数据：只空这一项


# ---------------------------------------------------------------- 只读确认时刻之前、只算一次
class Reads:
    """包住仓储：记下盘面取数用到的每个时间窗。"""

    def __init__(self, repo: MarketRepo) -> None:
        self.repo = repo
        self.windows: list[tuple[str, int, int]] = []

    def __getattr__(self, name: str) -> Any:
        method = getattr(self.repo, name)

        def call(*args: Any) -> Any:
            self.windows.append((name, args[-2], args[-1]))
            return method(*args)

        return call


def _rebuilt(repo: MarketRepo, rules: StructureRules, cfg: EngineCfg) -> PivotsBlock:
    prev = rebuild(repo, rules, cfg, START).prev
    assert prev is not None
    assert prev.pivots is not None
    return prev.pivots


def _attach(repo: MarketRepo, rules: StructureRules, block: PivotsBlock, store: Any) -> PivotsBlock:
    """从头给 `block` 补一遍盘面，读库走 `store`；失败直接抛出（历史回放的用法）。"""
    frame = load_history(repo, rules, "BTC", history_params(START, Tuning())).frame(START)
    return PivotContexts(store, rules, "BTC").attach(block, None, frame, isolate=False)


def test_every_read_ends_at_the_confirmation(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg
) -> None:
    seeded(repo)
    reads = Reads(repo)
    before = _rebuilt(repo, structure_rules, sentinel_cfg)
    block = _attach(repo, structure_rules, before, reads)
    ends = {p.confirmed_ms for level in block.levels for p in level.confirmed}
    assert {name for name, *_ in reads.windows} == {
        "flow_hours", "oi_snaps", "liq_buckets", "funding_snaps",
    }  # fmt: skip
    for name, _, end_ms in reads.windows:
        limit = next(ms for ms in sorted(ends) if end_ms <= ms + 1)
        assert end_ms <= limit + 1, name  # 右端不含：最多到确认时刻本身
    assert max(end_ms for _, _, end_ms in reads.windows) <= max(ends) + 1


def test_settled_contexts_are_carried_without_reading_again(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    for close_ms in CLOSES:
        live.around(close_ms)
    before = live.round(END)

    def refuse(*args: Any) -> Any:
        raise AssertionError("已经定下来的盘面不该再读库")

    monkeypatch.setattr(live.repo, "flow_hours", refuse)
    monkeypatch.setattr(live.repo, "funding_snaps", refuse)
    assert live.round(END + MIN) == before


# ---------------------------------------------------------------- 缺数据与失败
def test_missing_inputs_leave_only_their_own_fields_empty(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg
) -> None:
    seed_bars(repo, 8 * 1440)  # 只有 K 线：没有持仓量、强平、费率
    prev = rebuild(repo, structure_rules, sentinel_cfg, START).prev
    assert prev is not None
    for point in points(prev.pivots):
        assert isinstance(point.context, PivotContext)
        has = {k for k, v in point.context.model_dump().items() if v is not None}
        assert has == {"vol_x", "perp_net_btc", "spot_net_btc"}


def test_a_failing_read_never_costs_the_pivots_block(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg,
    fake: FakeCalcs, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    seeded(repo)
    pipeline: P2Pipeline = live_pipeline(repo, structure_rules, sentinel_cfg, fake)
    restored = rebuild(repo, structure_rules, sentinel_cfg, START)
    assert restored.prev is not None
    assert restored.prev.pivots is not None
    pipeline.adopt(restored)
    arrivals = Arrivals(repo, START)
    arrivals.until(CLOSES[0] + 5_000)

    def locked(*args: Any) -> Any:
        raise StorageError("库被锁住了")

    with monkeypatch.context() as patch:
        patch.setattr(repo, "funding_snaps", locked)
        result = pipeline.run(P2Inputs(CLOSES[0] + 5_000, 97_000.0))
        assert result.failed == ()
        block = result.blocks["pivots"]
        assert isinstance(block, PivotsBlock)
        fresh = [p for p in points(block) if p.confirmed_ms == CLOSES[0]]
        assert [p.context for p in fresh] == [None] * len(fresh)
        assert all(p.context is not None for p in points(block) if p.confirmed_ms < CLOSES[0])
        with pytest.raises(StorageError):  # 历史回放不许悄悄少算
            _attach(repo, structure_rules, restored.prev.pivots, repo)

    healed = pipeline.run(P2Inputs(CLOSES[0] + MIN + 5_000, 97_000.0)).blocks["pivots"]
    assert isinstance(healed, PivotsBlock)
    assert all(p.context is not None for p in points(healed))  # 还没落定：下一轮就补上


def test_a_failure_that_outlives_the_settling_time_is_still_made_up(
    live: Live, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """读库一直失败到该定下来的时候：空着的那份不能当成最终结果，读得出来的那一轮就补上。

    失败期间每轮都在重试，带堆栈的日志只记第一次；恢复时说一声。
    """
    caplog.set_level(logging.INFO, logger="market.runtime.p2.pivot_contexts")
    close_ms = CLOSES[0]

    def locked(*args: Any) -> Any:
        raise StorageError("库被锁住了")

    with monkeypatch.context() as patch:
        patch.setattr(live.repo, "funding_snaps", locked)
        for now_ms in (close_ms + 5_000, close_ms + LIVE_SETTLE_MS + MIN):
            fresh = [p for p in points(live.round(now_ms)) if p.confirmed_ms == close_ms]
            assert [p.context for p in fresh] == [None]
    healed = live.round(close_ms + LIVE_SETTLE_MS + 2 * MIN)
    assert all(p.context is not None for p in points(healed))
    said = [r.getMessage() for r in caplog.records if r.getMessage().startswith("pivot_context_")]
    failing = sum(p.confirmed_ms >= START for level in healed.levels for p in level.confirmed)
    expected = ["pivot_context_failed"] * failing + ["pivot_context_recovered"] * failing
    assert said == expected  # 失败了两轮，每个拐点仍只各记一次


def test_a_failure_during_the_rebuild_is_made_up_by_the_live_rounds(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg,
    fake: FakeCalcs, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """重建与线上各有一份计算器：重建时读不出来而留空的，换到线上以后不能当成「确实什么都没有」。"""
    seeded(repo)

    def locked(*args: Any) -> Any:
        raise StorageError("库被锁住了")

    with monkeypatch.context() as patch:
        patch.setattr(repo, "liq_buckets", locked)
        restored = rebuild(repo, structure_rules, sentinel_cfg, START)
    assert restored.prev is not None
    assert {p.context for p in points(restored.prev.pivots)} == {None}

    pipeline = live_pipeline(repo, structure_rules, sentinel_cfg, fake)
    pipeline.adopt(restored)
    block = pipeline.run(P2Inputs(START + LIVE_SETTLE_MS + MIN, 97_000.0)).blocks["pivots"]
    assert isinstance(block, PivotsBlock)
    assert all(p.context is not None for p in points(block))


def test_a_pivot_with_nothing_known_is_looked_up_only_once(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg
) -> None:
    """七项确实都没有的拐点：算过一次就记住，不在以后每一轮都去读库。"""
    seeded(repo)
    before = _rebuilt(repo, structure_rules, sentinel_cfg)
    frame = load_history(repo, structure_rules, "BTC", history_params(START, Tuning())).frame(START)
    bare = replace(frame, bars=lambda *_: ())
    reads = Reads(open_repo("sqlite://"))  # 空库：什么都读不到
    contexts = PivotContexts(cast("Any", reads), structure_rules, "BTC")
    try:
        first = contexts.attach(before, None, bare, isolate=False)
        assert {p.context for p in points(first)} == {None}
        reads.windows.clear()
        prev = Snapshot(START, "BTC", None, frozenset(), pivots=first)
        assert contexts.attach(before, prev, bare, isolate=False) == first
        assert reads.windows == []
    finally:
        reads.repo.close()


# ---------------------------------------------------------------- 数值与手算对得上
def test_runtime_values_match_the_arithmetic_done_by_hand(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg
) -> None:
    """接线不能取错：窗口从极值那根开盘起，永续、现货各取各的，别的场所与市场不混进来。

    期望值从造数的公式直接加出来，不经过仓储与计算函数。
    """
    seeded(repo)
    minutes = range((START - T0) // MIN)
    repo.upsert_bars_1m(  # 现货的买卖量与永续不同，且逐分钟变化
        [replace(bar_1m("binance", "spot", m), buy_base=0.1, sell_base=0.2 + m % 7 / 10)
         for m in minutes]
    )  # fmt: skip
    found = [p for p in points(_rebuilt(repo, structure_rules, sentinel_cfg)) if p.context]
    assert found
    for point in found:
        window = range((point.extreme_ms - T0) // MIN, (point.confirmed_ms - T0) // MIN)
        stamps = [T0 + m * MIN for m in window]
        buckets = [liq_bucket(v, ts) for v in LIQ_VENUES for ts in stamps]
        before, after = (
            sum(oi_snap(v, ts).oi_base for v in OI_VENUES)
            for ts in (point.extreme_ms, point.confirmed_ms)
        )
        context = point.context
        assert context is not None
        assert context.perp_net_btc == pytest.approx(0.2 * len(window), abs=1e-3)
        assert context.spot_net_btc == pytest.approx(
            sum(-0.1 - m % 7 / 10 for m in window), abs=1e-3
        )
        assert context.liq_long_usd_m == pytest.approx(
            sum(b.long_usd for b in buckets) / 1e6, abs=1e-4
        )
        assert context.liq_short_usd_m == pytest.approx(
            sum(b.short_usd for b in buckets) / 1e6, abs=1e-4
        )
        if point.confirmed_ms < START:  # 恰好在 START 那一刻的读数还没落库，用的是前一条
            assert context.oi_chg_pct == pytest.approx((after / before - 1) * 100, abs=1e-4)
        assert context.vol_x == 1.0  # 每分钟的成交量都一样


def test_the_event_carries_the_context_of_its_own_round(live: Live) -> None:
    """哨兵看到的拐点与发布的是同一份：快照里的已经补好了盘面。"""
    live.around(CLOSES[0])
    snapshot = live.pipeline._prev
    assert snapshot is not None
    assert snapshot.pivots == live.round(CLOSES[0] + LIVE_SETTLE_MS + 4 * MIN)
    assert all(p.context is not None for p in points(snapshot.pivots))


def test_only_the_context_is_added(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg
) -> None:
    seeded(repo)
    before = _rebuilt(repo, structure_rules, sentinel_cfg)
    after = _attach(repo, structure_rules, before, repo)

    def bare(block: PivotsBlock) -> Any:
        inside = {"confirmed": {"__all__": {"context"}}}
        return block.model_dump(exclude={"levels": {"__all__": inside}})

    assert bare(before) == bare(after)
    assert PivotsBlock.model_validate(after.model_dump(mode="json")) == after
