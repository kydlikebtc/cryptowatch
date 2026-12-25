"""群体净变化在运行时里：逐分钟登记、重启接着用、落库失败与停机时如实给 null。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

import pytest

from chain.domain import HlPositionChange, HlPositionCur, HlTag, TrackedPosition
from chain.errors import StorageError
from chain.runtime import states
from chain.runtime.hl_buffer import HlWriteBuffer
from chain.runtime.hl_groups import LEDGER_VERSION
from chain.runtime.hl_part import HlPart
from chain.runtime.tuning import MINUTE_MS
from chain.testing import (
    NOW_MS,
    ManualClock,
    MemoryChainStore,
    make_account,
    make_ctx,
    make_position,
    make_position_cur,
    make_tracked,
)
from chain.universe import AccountObservation, UniverseSnapshot
from contract import GroupFlow, HlPositionsBlock

from .harness import FakeUniverse, clock_at
from .test_hl_pipeline import make_part

HOUR_MIN: Final = 60
BYSTANDER: Final = 9
"""一户不属于任何群体的，保证每一轮都有仓位可看。"""


class Rig:
    """一个标签地址的小世界：每分钟组装一轮，改仓位时走真实的回调与落库。"""

    def __init__(self, store: MemoryChainStore | None = None) -> None:
        self.clock: ManualClock = clock_at()
        self.store = store or MemoryChainStore()
        self.held: dict[int, tuple[float, HlTag | None]] = {BYSTANDER: (1_000.0, None)}
        self.last: dict[int, HlPositionCur] = {}
        self.part, self.universe = self._make()

    def _make(self) -> tuple[HlPart, FakeUniverse]:
        part, universe, _ = make_part(self.clock, self.store, self._snapshot())
        return part, universe

    def _snapshot(self) -> UniverseSnapshot:
        now_ms = self.clock.now_ms()
        rows: Sequence[TrackedPosition] = [
            make_tracked(make_position(i, size, ts_ms=now_ms), tag=tag, last_ok_ms=now_ms)
            for i, (size, tag) in self.held.items() if size
        ]  # fmt: skip
        return UniverseSnapshot(
            now_ms, make_ctx(oi_base=2_000.0, ts_ms=now_ms), tuple(rows),
            (("hot", len(rows)), ("warm", 0), ("tail", 0), ("cold", 0)), 1_000, 0, NOW_MS,
        )  # fmt: skip

    async def poll(self, index: int, size: float, tag: HlTag | None = "smart") -> None:
        """轮询到第 index 户现在有多少仓位。"""
        now_ms = self.clock.now_ms()
        position = make_position(index, size, ts_ms=now_ms) if size else None
        cur = make_position_cur(index, position, ts_ms=now_ms)
        account = make_account(index, position, ts_ms=now_ms)
        await self.part.sink.on_account(
            AccountObservation(self.last.get(index), account, cur, "poll", 97_000.0, None, None)
        )
        self.last[index] = cur
        self.held[index] = (size, tag)

    async def minutes(self, n: int) -> HlPositionsBlock:
        """往后走 n 分钟，每分钟一轮；返回最后一轮的块。"""
        for _ in range(n):
            self.clock.advance(MINUTE_MS)
            block = await self.round()
        return block

    async def round(self) -> HlPositionsBlock:
        self.universe.current = self._snapshot()
        return await self.part.build(self.clock.now_ms(), ())

    async def restart(self) -> None:
        self.part, self.universe = self._make()
        await self.part.restore(self.clock.now_ms())


def smart(block: HlPositionsBlock) -> GroupFlow | None:
    return block.tags[0].flow_1h


def band_flow(block: HlPositionsBlock) -> tuple[float | None, float | None]:
    """现价所在带近 1 小时的（加仓, 减仓），百万美元。"""
    assert block.cost_bands is not None
    (band,) = [b for b in block.cost_bands if b.state_code == "at_price"]
    return band.add_1h_usd_m, band.sub_1h_usd_m


async def test_flow_appears_after_a_full_window_and_splits_trading_from_enrolment() -> None:
    """1 号从 100 加到 130；2 号中途才第一次看到，带着 200。净变化 230 = 加减仓 30 + 新纳入 200。"""
    rig = Rig()
    await rig.poll(1, 100.0)
    await rig.round()
    await rig.minutes(20)
    await rig.poll(1, 130.0)
    await rig.poll(2, 200.0)
    assert smart(await rig.minutes(39)) is None  # 第 59 分钟，差一分钟
    block = await rig.minutes(1)
    assert smart(block) == GroupFlow(traded_net_btc=30.0, enrolled_net_btc=200.0, traded_n=1)
    assert block.tags[0].flow_24h is None
    assert smart(await rig.minutes(21)) == GroupFlow(  # 两件事都移出窗口
        traded_net_btc=0.0, enrolled_net_btc=0.0, traded_n=0
    )


async def test_ledger_survives_a_restart_inside_the_window() -> None:
    rig = Rig()
    await rig.poll(1, 100.0)
    await rig.round()
    await rig.minutes(30)
    await rig.restart()
    await rig.poll(1, 90.0)
    flow = smart(await rig.minutes(30))
    assert flow == GroupFlow(traded_net_btc=-10.0, enrolled_net_btc=0.0, traded_n=1)


async def test_window_starting_inside_an_outage_is_unknown() -> None:
    rig = Rig()
    await rig.poll(1, 100.0)
    await rig.round()
    await rig.minutes(10)
    rig.clock.advance(30 * MINUTE_MS)  # 停机：第 10 到第 40 分钟没人看着
    await rig.restart()
    await rig.poll(1, 70.0)
    known = [smart(await rig.minutes(1)) for _ in range(HOUR_MIN + 5)]  # 第 41 到第 105 分钟
    assert known[:19] == [None] * 19  # 到第 59 分钟：还没攒满一小时
    # 第 60 到第 70 分钟：起点在停机之前，整段停机都在窗口里，净额算得出
    assert [f and f.traded_net_btc for f in known[19:30]] == [-30.0] * 11
    assert known[30:60] == [None] * 30  # 第 71 到第 100 分钟：起点落在停机里
    assert [f and (f.traded_net_btc, f.enrolled_net_btc) for f in known[60:]] == [(0.0, 0.0)] * 5


async def test_a_change_after_a_long_unchecked_stretch_is_not_trading() -> None:
    """2 号上次查询在 3 小时前（降到冷层），窗口里才发现它多了 60：说不清何时买的，不算加减仓。"""
    rig = Rig()
    await rig.poll(1, 100.0)
    await rig.poll(2, 0.0)
    await rig.round()
    await rig.minutes(180)
    await rig.poll(2, 60.0)
    flow = smart(await rig.minutes(1))
    assert flow == GroupFlow(traded_net_btc=0.0, enrolled_net_btc=60.0, traded_n=0)


async def test_poll_gaps_seen_after_the_last_round_survive_a_shutdown() -> None:
    """最后一轮之后才发现的变化，正常停机时也要登记；丢了的话重启后会被当成刚买的。"""
    rig = Rig()
    await rig.poll(1, 100.0)
    await rig.poll(2, 0.0)
    await rig.round()
    await rig.minutes(180)
    rig.clock.advance(MINUTE_MS // 2)
    await rig.poll(2, 60.0)
    await rig.part.aclose(rig.clock.now_ms())
    await rig.restart()
    flow = smart(await rig.minutes(1))
    assert flow == GroupFlow(traded_net_btc=0.0, enrolled_net_btc=60.0, traded_n=0)


async def test_a_change_at_the_very_start_of_the_window_is_outside_it() -> None:
    """窗口左开右闭：起点那一刻发现的变化，那一轮已经看到了，再算一次就重复了。"""
    rig = Rig()
    await rig.poll(1, 100.0)
    await rig.round()
    await rig.minutes(10)
    await rig.poll(1, 130.0)
    await rig.round()
    assert smart(await rig.minutes(50)) == GroupFlow(
        traded_net_btc=30.0, enrolled_net_btc=0.0, traded_n=1
    )
    assert smart(await rig.minutes(10)) == GroupFlow(
        traded_net_btc=0.0, enrolled_net_btc=0.0, traded_n=0
    )


async def test_a_change_seen_just_after_the_round_time_is_still_trading() -> None:
    """轮次的时刻定下之后、取快照之前到的变化：快照里有，变动表也要读到，否则会当成范围变化。"""
    rig = Rig()
    await rig.poll(1, 100.0)
    await rig.round()
    await rig.minutes(59)
    rig.clock.advance(MINUTE_MS)
    now_ms = rig.clock.now_ms()
    rig.clock.advance(400)
    await rig.poll(1, 160.0)
    rig.universe.current = rig._snapshot()
    flow = smart(await rig.part.build(now_ms, ()))
    assert flow == GroupFlow(traded_net_btc=60.0, enrolled_net_btc=0.0, traded_n=1)


async def test_cohorts_are_read_together_with_the_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    """落库期间到的轮询不能只改原班登记、不改快照：两边要是同一刻的。"""
    rig = Rig()
    await rig.poll(1, 100.0)
    seen: list[int] = []
    write, compute = HlWriteBuffer.flush, HlPart._compute

    async def flush(self: HlWriteBuffer) -> bool:
        if not seen:
            seen.append(0)
            await rig.poll(2, 50.0)
        return await write(self)

    def spy(self: HlPart, inputs: Any) -> HlPositionsBlock:
        seen.append(len(inputs.cohorts))
        return compute(self, inputs)

    monkeypatch.setattr(HlWriteBuffer, "flush", flush)
    monkeypatch.setattr(HlPart, "_compute", spy)
    await rig.round()
    await rig.round()
    assert seen == [0, 1, 2]


async def test_unflushed_changes_make_this_round_unknown(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """变动写不进库时表比快照旧：给 null，不把刚加的仓错记成追踪范围变化；写进去后自动恢复。"""

    class Flaky(MemoryChainStore):
        broken = False

        def insert_position_changes(self, rows: Sequence[HlPositionChange]) -> int:
            if self.broken:
                raise StorageError("写不进")
            return super().insert_position_changes(rows)

    store = Flaky()
    rig = Rig(store)
    await rig.poll(1, 100.0)
    await rig.round()
    await rig.minutes(59)
    store.broken = True
    await rig.poll(1, 160.0)
    assert smart(await rig.minutes(1)) is None
    assert any(r.getMessage() == "hl_group_flow_skipped" for r in caplog.records)
    store.broken = False
    flow = smart(await rig.minutes(1))
    assert flow == GroupFlow(traded_net_btc=60.0, enrolled_net_btc=0.0, traded_n=1)


async def test_snapshot_is_taken_before_the_flush(monkeypatch: pytest.MonkeyPatch) -> None:
    """先落库再取快照的话，两步之间到的变化只在快照里、不在表里，会被当成范围变化。"""
    rig = Rig()
    order: list[str] = []
    take, write = FakeUniverse.snapshot, HlWriteBuffer.flush

    def snapshot(self: FakeUniverse) -> UniverseSnapshot:
        order.append("snapshot")
        return take(self)

    async def flush(self: HlWriteBuffer) -> bool:
        order.append("flush")
        return await write(self)

    monkeypatch.setattr(FakeUniverse, "snapshot", snapshot)
    monkeypatch.setattr(HlWriteBuffer, "flush", flush)
    await rig.round()
    assert order == ["snapshot", "flush"]


async def test_repeating_a_round_changes_nothing() -> None:
    rig = Rig()
    await rig.poll(1, 100.0)
    await rig.round()
    first = await rig.minutes(HOUR_MIN)
    saved = rig.store.load_calc_state(states.KEY_HL_GROUPS)
    assert (await rig.round()).tags == first.tags
    assert rig.store.load_calc_state(states.KEY_HL_GROUPS) == saved
    assert saved is not None
    assert saved.rule_version == LEDGER_VERSION


async def test_poll_gaps_are_taken_once_and_skip_the_first_sight() -> None:
    rig = Rig()
    await rig.poll(1, 100.0)
    assert rig.part.sink.take_gaps() == ()  # 第一次看到，没有「上一次查询」
    rig.clock.advance(MINUTE_MS)
    await rig.poll(1, 120.0)
    (gap,) = rig.part.sink.take_gaps()
    assert (gap.known_ms, gap.seen_ms) == (NOW_MS, NOW_MS + MINUTE_MS)
    assert rig.part.sink.take_gaps() == ()


# ---------------------------------------------------------------- 现价带的加减仓：同一份登记


async def test_band_flow_needs_an_unbroken_hour_and_then_matches_the_changes() -> None:
    rig = Rig()
    await rig.poll(1, 100.0)
    await rig.round()
    await rig.minutes(20)
    await rig.poll(1, 130.0)
    assert band_flow(await rig.minutes(39)) == (None, None)  # 第 59 分钟，差一分钟
    block = await rig.minutes(1)
    assert band_flow(block) == (2.91, 0.0)
    assert smart(block) == GroupFlow(traded_net_btc=30.0, enrolled_net_btc=0.0, traded_n=1)


async def test_band_flow_hides_changes_that_piled_up_during_a_sleep() -> None:
    """2026-12-25 的真事：睡 2 小时 23 分，醒来把整段的加减仓都算成了「近 1 小时」。"""
    rig = Rig()
    await rig.poll(1, 100.0)
    await rig.round()
    assert band_flow(await rig.minutes(70)) == (0.0, 0.0)
    rig.clock.advance(143 * MINUTE_MS)
    await rig.poll(1, 400.0)
    seen = [band_flow(await rig.minutes(1)) for _ in range(HOUR_MIN + 3)]
    assert seen[:HOUR_MIN] == [(None, None)] * HOUR_MIN
    assert seen[HOUR_MIN:] == [(0.0, 0.0)] * 3  # 连续看满一小时：恢复显示，那笔已移出窗口


async def test_band_flow_and_group_flow_agree_after_a_quick_restart() -> None:
    """重启几十秒不算断：登记从库里接着用，两边都照常给，而且是同一笔变化。"""
    rig = Rig()
    await rig.poll(1, 100.0)
    await rig.round()
    await rig.minutes(61)
    await rig.restart()
    await rig.poll(1, 90.0)
    block = await rig.minutes(1)
    assert smart(block) == GroupFlow(traded_net_btc=-10.0, enrolled_net_btc=0.0, traded_n=1)
    assert band_flow(block) == (0.0, 0.97)


async def test_band_flow_and_group_flow_agree_after_a_long_outage() -> None:
    """停机 30 分钟后重启：净额看两头，整段停机都在窗口里时算得出；加、减要逐笔看着，算不出。"""
    rig = Rig()
    await rig.poll(1, 100.0)
    await rig.round()
    await rig.minutes(65)
    rig.clock.advance(30 * MINUTE_MS)
    await rig.restart()
    await rig.poll(1, 70.0)
    block = await rig.minutes(1)
    assert smart(block) == GroupFlow(traded_net_btc=-30.0, enrolled_net_btc=0.0, traded_n=1)
    assert band_flow(block) == (None, None)
    both = [(smart(b), band_flow(b)) for b in [await rig.minutes(1) for _ in range(HOUR_MIN)]]
    # 两边在同一轮恢复：窗口起点都回到「一直看着」的那一段。
    assert both[-2] == (None, (None, None))
    assert both[-1] == (
        GroupFlow(traded_net_btc=0.0, enrolled_net_btc=0.0, traded_n=0), (0.0, 0.0),
    )  # fmt: skip


async def test_band_flow_is_null_while_changes_cannot_be_saved() -> None:
    """变动没落库时表里缺着，照加会少算；与群体净变化一样给 null。"""

    class Flaky(MemoryChainStore):
        broken = False

        def insert_position_changes(self, rows: Sequence[HlPositionChange]) -> int:
            if self.broken:
                raise StorageError("写不进")
            return super().insert_position_changes(rows)

    store = Flaky()
    rig = Rig(store)
    await rig.poll(1, 100.0)
    await rig.round()
    await rig.minutes(61)
    store.broken = True
    await rig.poll(1, 160.0)
    block = await rig.minutes(1)
    assert (smart(block), band_flow(block)) == (None, (None, None))
    store.broken = False
    assert band_flow(await rig.minutes(1)) == (5.82, 0.0)
