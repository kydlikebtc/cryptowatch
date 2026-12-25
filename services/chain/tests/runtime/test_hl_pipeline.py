"""HL 主线：动向的有状态外壳、运行器回调、整块组装。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from chain.domain import (
    HlAccountState,
    HlPositionCur,
    HlProfile,
    HlTag,
    StreamGap,
)
from chain.errors import StorageError
from chain.runtime import states
from chain.runtime.hl_buffer import HlWriteBuffer
from chain.runtime.hl_liq import LiqWatcher
from chain.runtime.hl_moves import HlMemory, MovesTracker
from chain.runtime.hl_part import HlPart
from chain.runtime.hl_sink import HlSink
from chain.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS, Tuning
from chain.testing import (
    BASE_PRICE,
    NOW_MS,
    FakeBudget,
    FakeHlInfo,
    ManualClock,
    MemoryChainStore,
    assert_no_full_address,
    make_account,
    make_ctx,
    make_fill,
    make_position,
    make_position_cur,
    make_tracked,
    make_trade,
    synthetic_address,
)
from chain.universe import AccountObservation, UniverseSnapshot
from netkit import CollectorError

from .harness import RULES, A, FakeUniverse, clock_at, settle, suspect, trade

WHALE_BTC = 120.0  # × $97k ≈ $1,160 万


def profile(days: int, tag: HlTag | None = None, index: int = 1) -> HlProfile:
    return HlProfile(
        synthetic_address(index), days, NOW_MS, 12, 66.0, 350_000.0, 1e8, 0, 10.0, 300, tag,
        RULES.profiles.rule_version, NOW_MS,
    )  # fmt: skip


def tracker(settle_ms: int = 2_000) -> MovesTracker:
    return MovesTracker(
        symbol="BTC", rules=RULES.profiles, window_h=RULES.hl_calc.events.window_h,
        settle_ms=settle_ms, adopt_ms=600_000,
    )  # fmt: skip


# ---------------------------------------------------------------- 动向
def test_trades_wait_until_settled() -> None:
    moves = tracker()
    moves.set_profile("smart", profile(7))
    moves.add([trade(1, 40, 0)])
    moves.advance(NOW_MS + 500)
    assert moves.events(NOW_MS + 500, 10) == ()
    moves.add([trade(2, 20, 40)])  # 同一毫秒、晚到半秒
    moves.advance(NOW_MS + 2_500)
    (event,) = moves.events(NOW_MS + 2_500, 10)
    assert event.action == "open"
    assert event.delta_btc == pytest.approx(60)
    assert event.d7 is not None
    assert event.d7.rounds_n == 12


def test_whale_close_is_still_reported_after_it_is_flat() -> None:
    moves = tracker(0)
    moves.confirm(make_account(1, make_position(1, WHALE_BTC)), BASE_PRICE, NOW_MS)
    later = NOW_MS + 10_000
    moves.add([trade(5, WHALE_BTC, WHALE_BTC, side="sell", ts_ms=later)])
    moves.advance(later)
    moves.confirm(make_account(1, ts_ms=later + 1_000), BASE_PRICE, later + 1_000)
    (event,) = moves.events(later + 1_000, 10)
    assert (event.action, event.confirmed, event.is_whale) == ("close", True, True)


def smart_tracker() -> MovesTracker:
    moves = tracker()
    moves.set_profile("smart", profile(7))
    return moves


@pytest.mark.parametrize(
    ("first", "second", "held", "expected"),
    [
        # 开多 150，5 秒后全部平掉，第 6 秒轮询到 0：不许凭空变成「平空 150」
        ((150, 0, "buy", 0), (150, 150, "sell", 5_000), (0, 6_000), ["close long", "open long"]),
        # 先减 100，9 秒后再减 50，第 10 秒轮询到 0：第一笔仍是减仓
        (
            (100, 150, "sell", 0),
            (50, 50, "sell", 9_000),
            (0, 10_000),
            ["close long", "reduce long"],
        ),
        # 开多 150，9 秒后再买 150，第 10 秒轮询到 300：第一笔仍是开仓
        ((150, 0, "buy", 0), (150, 150, "buy", 9_000), (300, 10_000), ["add long", "open long"]),
    ],
)
def test_poll_that_already_contains_unfed_trades(
    first: tuple[float, float, Any, int], second: tuple[float, float, Any, int],
    held: tuple[float, int], expected: list[str],
) -> None:  # fmt: skip
    """轮询结果已包含最近两秒的成交，而它们还没喂进来：确认要等到同样新的成交都到齐。"""
    moves = smart_tracker()
    size, polled = held[0], NOW_MS + held[1]
    for tid, (amount, prev, side, at) in enumerate((first, second)):
        moves.add([trade(tid, amount, prev, side=side, ts_ms=NOW_MS + at)])
    position = make_position(1, size) if size else None
    moves.confirm(make_account(1, position, ts_ms=polled), BASE_PRICE, polled)
    moves.advance(polled + 2_000)
    events = moves.events(polled + 2_000, 10)
    assert [f"{e.action} {e.side}" for e in events] == expected
    assert all(e.confirmed for e in events)


def test_newly_qualified_address_gets_its_earlier_fills() -> None:
    """从零开到鲸的门槛是许多笔成交；越线前那几笔不能丢，否则「开仓」会变成「加仓」。"""
    moves = tracker(0)
    size, step = 0.0, 20.0
    for i in range(6):
        ts_ms = NOW_MS + i * 1_000
        moves.add([trade(i, step, size, ts_ms=ts_ms)])
        size += step
        moves.advance(ts_ms)
    events = moves.events(NOW_MS + 6_000, 10)
    assert [e.action for e in events] == ["open"]
    assert events[0].delta_btc == pytest.approx(120)


def test_restart_continues_from_saved_state_and_confirms() -> None:
    before = tracker(0)
    before.set_profile("smart", profile(7))
    before.add([trade(1, 40, 0)])
    before.advance(NOW_MS)
    late = trade(2, 10, 40, ts_ms=NOW_MS + 3_000)
    after = tracker(0)
    after.restore(
        HlMemory(
            state=before.state,
            trades=(trade(1, 40, 0), late),
            positions=(make_position_cur(1, make_position(1, 50), ts_ms=NOW_MS + 9_000),),
            profiles=(profile(30, "smart"), profile(7)),
        ),
        NOW_MS + 60_000,
    )
    (event,) = after.events(NOW_MS + 60_000, 10)
    assert event.confirmed
    assert event.delta_btc == pytest.approx(50)


def test_restart_without_state_rebuilds_from_trades() -> None:
    moves = tracker(0)
    moves.restore(HlMemory(trades=(trade(1, 40, 0),), profiles=(profile(30, "weak"),)), NOW_MS)
    assert [e.tag for e in moves.events(NOW_MS, 10)] == ["weak"]


async def test_rebuild_without_state_reads_trades_in_segments_and_saves_progress() -> None:
    """规则改版后要重放 72 小时：分段读、逐段保存，不许一次把几百万行读进内存。"""
    clock, store = clock_at(), MemoryChainStore()
    first = NOW_MS - 50 * HOUR_MS
    store.insert_tracked_trades(
        [
            trade(1, 40, 0, ts_ms=first),
            trade(2, 40, 40, ts_ms=first + 1_000),
            trade(3, 80, 80, side="sell", ts_ms=NOW_MS - HOUR_MS),
            # 越过鲸的门槛要到最后一段才看得出来，第一段的成交也不许丢
            trade(4, 50, 0, index=2, ts_ms=first), trade(5, 90, 50, index=2, ts_ms=NOW_MS - 5_000),
        ]
    )  # fmt: skip
    store.upsert_profiles([profile(30, "smart"), profile(7)])
    spans: list[int] = []
    saved: list[int] = []
    read, save = store.tracked_trades, store.save_calc_state

    def tracked(symbol: str, start_ms: int, end_ms: int) -> Any:
        spans.append(end_ms - start_ms)
        return read(symbol, start_ms, end_ms)

    def note(state: Any) -> None:
        saved.append(state.cursor_ms)
        save(state)

    store.tracked_trades = tracked  # type: ignore[method-assign]
    store.save_calc_state = note  # type: ignore[method-assign, assignment]
    part, _, _ = make_part(clock, store, snapshot(120))
    await part.restore(NOW_MS)
    assert max(spans) <= Tuning().moves_segment_h * HOUR_MS
    assert len(saved) >= 2
    events = part.moves.events(NOW_MS, 10)
    assert [(e.action, e.delta_btc) for e in events] == [
        ("add", 90), ("close", 80), ("open", 80), ("open", 50),
    ]  # fmt: skip


async def test_moves_are_saved_only_when_they_changed() -> None:
    clock, store = clock_at(), MemoryChainStore()
    part, _, _ = make_part(clock, store, snapshot(120))
    saved: list[str] = []
    save = store.save_calc_state

    def note(state: Any) -> None:
        saved.append(state.key)
        save(state)

    store.save_calc_state = note  # type: ignore[method-assign, assignment]
    await part.sink.refresh_profile(A)
    for step in range(3):
        await part.build(NOW_MS + step * MINUTE_MS, ())
    assert saved.count(states.KEY_MOVES) == 1
    await part.sink.on_trade(make_trade(7, 1, 2, 30.0, ts_ms=NOW_MS + 3 * MINUTE_MS), {A: 0.0})
    await part.build(NOW_MS + 4 * MINUTE_MS, ())
    assert saved.count(states.KEY_MOVES) == 2


# ---------------------------------------------------------------- 回调与整块
class Profiles:
    def __init__(self, tag: HlTag | None = "smart", fail: bool = False) -> None:
        self.tag, self.fail = tag, fail

    async def refresh(self, address: str) -> tuple[HlProfile, HlProfile]:
        if self.fail:
            raise CollectorError("取不到")
        return profile(30, self.tag), profile(7)


def snapshot(*positions: float, now_ms: int = NOW_MS) -> UniverseSnapshot:
    tracked = tuple(
        make_tracked(make_position(i, size, liq_price=90_000.0, ts_ms=now_ms), is_whale=size > 100)
        for i, size in enumerate(positions, start=1)
    )
    oi_base = 1.1 * sum(positions) or 400.0  # 覆盖率约 91%
    return UniverseSnapshot(
        now_ms, make_ctx(oi_base=oi_base, ts_ms=now_ms), tracked,
        (("hot", len(tracked)), ("warm", 0), ("tail", 0), ("cold", 5)), 1_000, 0, NOW_MS,
    )  # fmt: skip


def make_part(
    clock: ManualClock, store: MemoryChainStore, shot: UniverseSnapshot,
    profiles: Profiles | None = None,
) -> tuple[HlPart, FakeUniverse, FakeHlInfo]:  # fmt: skip
    tuning = Tuning(moves_settle_ms=0)
    info = FakeHlInfo(clock, FakeBudget(clock))
    buffer = HlWriteBuffer(store, max_rows=1_000)
    moves = tracker(0)
    liq = LiqWatcher(info, save=buffer.add_liq_event, save_change=buffer.add_change, max_attempts=2)
    sink = HlSink(
        rules=RULES.hl_calc, buffer=buffer, moves=moves, liq=liq,
        profiles=profiles or Profiles(), clock=clock,
    )  # fmt: skip
    universe = FakeUniverse(shot)
    sink.bind(universe)
    part = HlPart("BTC", store, RULES, tuning, universe, sink, buffer, moves, liq)
    return part, universe, info


def observe(
    prev: HlPositionCur | None, state: HlAccountState, cur: HlPositionCur,
    lo: float | None = None, hi: float | None = None, mark: float | None = BASE_PRICE,
) -> AccountObservation:  # fmt: skip
    return AccountObservation(prev, state, cur, "poll", mark, lo, hi)


async def test_account_updates_reach_store_and_block() -> None:
    clock, store = clock_at(), MemoryChainStore()
    part, _, _ = make_part(clock, store, snapshot(120, 60, 40))
    opened = make_position(1, 120, ts_ms=NOW_MS)
    await part.sink.on_account(
        observe(make_position_cur(1, ts_ms=NOW_MS - 60_000), make_account(1, opened),
                make_position_cur(1, opened))
    )  # fmt: skip
    block = await part.build(NOW_MS, ())
    assert block.coverage.state == "ok"
    assert store.positions("BTC")[0].size_base == 120
    (change,) = store.position_changes("BTC", 0, 2**60)
    assert (change.prev_size, change.new_size) == (0, 120)
    assert len(store.cohorts()) == 1
    assert len(store.agg_samples("BTC", 0, 2**60)) == 1
    assert states.load_or_none(store, states.KEY_HL_FLAGS, type(part._flags), None) is not None
    assert_no_full_address(block)


async def test_smart_trade_becomes_an_event_in_the_block() -> None:
    clock, store = clock_at(), MemoryChainStore()
    part, universe, _ = make_part(clock, store, snapshot(120))
    await part.sink.refresh_profile(A)
    assert universe.tags == {A: "smart"}
    await part.sink.on_trade(make_trade(7, 1, 2, 30.0), {A: 0.0})
    await part.sink.on_gap(StreamGap("BTC", NOW_MS - 9_000, NOW_MS))
    block = await part.build(NOW_MS, ())
    assert [e.action for e in block.smart_events] == ["open"]
    assert len(store.tracked_trades("BTC", 0, 2**60)) == 1
    assert_no_full_address(block)


async def test_profile_failure_is_left_to_the_runner() -> None:
    part, universe, _ = make_part(clock_at(), MemoryChainStore(), snapshot(), Profiles(fail=True))
    with pytest.raises(CollectorError):
        await part.sink.refresh_profile(A)
    assert universe.tags == {}


async def test_liquidation_is_detected_confirmed_and_shown() -> None:
    clock, store = clock_at(), MemoryChainStore()
    part, _, info = make_part(clock, store, snapshot(60))
    held = make_position(1, 60, liq_price=96_000.0, ts_ms=NOW_MS - 60_000)
    info.fills_by_address[A] = (
        make_fill(1, 9, "sell", 60, 60, ts_ms=NOW_MS - 10, liq_user=A, liq_method="market"),
    )
    prev = make_position_cur(1, held, ts_ms=NOW_MS - 60_000)
    gone = make_position_cur(1, ts_ms=NOW_MS)
    await part.sink.on_account(
        observe(prev, make_account(1, ts_ms=NOW_MS), gone, 95_500.0, 97_500.0)
    )
    await settle()
    block = await part.build(NOW_MS, ())
    assert len(block.liq_events) == 1
    assert store.position_changes("BTC", 0, 2**60)[0].cause == "liq"


@pytest.mark.parametrize("liquidated", [True, False])
async def test_a_twenty_percent_step_is_checked_against_the_fills(liquidated: bool) -> None:
    """大仓位先平 20%：查成交后确认的进列表；是自己减仓的只留一条排除记录。"""
    clock, store = clock_at(), MemoryChainStore()
    part, _, info = make_part(clock, store, snapshot(60))
    held = make_position(1, 60, liq_price=96_000.0, ts_ms=NOW_MS - 60_000)
    left = make_position(1, 48.00001, liq_price=95_000.0, ts_ms=NOW_MS)
    user, method = (A, "market") if liquidated else (None, None)
    info.fills_by_address[A] = (
        make_fill(
            1, 9, "sell", 11.99999, 60, ts_ms=NOW_MS - 10, liq_user=user, liq_method=method
        ),
    )  # fmt: skip
    await part.sink.on_account(
        observe(make_position_cur(1, held, ts_ms=NOW_MS - 60_000), make_account(1, left),
                make_position_cur(1, left), 95_500.0, 97_500.0)
    )  # fmt: skip
    await settle()
    block = await part.build(NOW_MS, ())
    assert [e.size_btc for e in block.liq_events] == ([11.99999] if liquidated else [])
    (row,) = store.hl_liq_events("BTC", 0, 2**60)
    assert row.status == ("confirmed" if liquidated else "rejected")
    assert store.position_changes("BTC", 0, 2**60)[0].cause == ("liq" if liquidated else "poll")


async def test_change_without_any_price_is_skipped_not_guessed() -> None:
    clock, store = clock_at(), MemoryChainStore()
    part, _, _ = make_part(clock, store, snapshot())
    flat = replace(make_position(1, 5), position_usd=0.0)
    await part.sink.on_account(
        observe(make_position_cur(1, flat), make_account(1), make_position_cur(1), mark=None)
    )
    held = make_position(1, 5)
    await part.sink.on_account(
        observe(make_position_cur(1), make_account(1, held), make_position_cur(1, held), mark=None)
    )
    await part.buffer.flush()
    (change,) = store.position_changes("BTC", 0, 2**60)
    assert change.mark_price == pytest.approx(BASE_PRICE)


async def test_part_restores_after_restart_and_closes_cleanly() -> None:
    clock, store = clock_at(), MemoryChainStore()
    part, _, _ = make_part(clock, store, snapshot(120))
    await part.sink.refresh_profile(A)
    await part.sink.on_trade(make_trade(7, 1, 2, 120.0), {A: 0.0})
    held = make_position(1, 120)
    await part.sink.on_account(
        observe(make_position_cur(1), make_account(1, held), make_position_cur(1, held))
    )
    store.upsert_profiles([profile(30, "smart"), profile(7)])
    store.upsert_hl_liq_events([suspect(NOW_MS - MINUTE_MS).row])
    await part.build(NOW_MS, ())
    await part.aclose(NOW_MS)

    clock.advance(MINUTE_MS)
    again, _, _ = make_part(clock, store, snapshot(120, now_ms=clock.now_ms()))
    await again.restore(clock.now_ms())
    assert again.liq.open_cases == 1
    assert len(again.sink.cohorts()) == 1
    assert again._flags.was_ok
    block = await again.build(clock.now_ms(), ())
    assert [e.action for e in block.smart_events] == ["open"]
    await again.aclose(clock.now_ms())


async def test_closed_cohorts_are_forgotten_after_retention() -> None:
    clock, store = clock_at(), MemoryChainStore()
    part, _, _ = make_part(clock, store, snapshot())
    held = make_position(1, 20)
    cur, flat = make_position_cur(1, held), make_position_cur(1, ts_ms=NOW_MS + 1_000)
    await part.sink.on_account(observe(None, make_account(1, held), cur))
    await part.sink.on_account(observe(cur, make_account(1), flat))
    assert [row.closed_ms for row in part.sink.cohorts()] == [NOW_MS + 1_000]
    assert part.forget_closed_cohorts(NOW_MS + HOUR_MS) == 0
    days = RULES.universe.retention_days.cohorts_closed
    assert part.forget_closed_cohorts(NOW_MS + round((days + 1) * DAY_MS)) == 1


async def test_cohort_share_counts_members_that_left_the_tracked_set() -> None:
    """原班里减到小额、转入冷层的成员不再出现在快照里：用它最后一次的仓位算，重启后也一样。"""
    clock, store = clock_at(), MemoryChainStore()
    part, _, _ = make_part(clock, store, snapshot(*[40.0] * 5))
    for index in range(1, 11):
        held = make_position(index, 40, ts_ms=NOW_MS - HOUR_MS)
        await part.sink.on_account(
            observe(None, make_account(index, held), make_position_cur(index, held))
        )
    for index in range(6, 11):
        held = make_position(index, 0.4)
        await part.sink.on_account(
            observe(None, make_account(index, held), make_position_cur(index, held))
        )

    def remain(block: Any) -> list[float | None]:
        return [band.cohort_remain_pct for band in block.cost_bands]

    assert remain(await part.build(NOW_MS, ())) == [50.5]
    again, _, _ = make_part(clock, store, snapshot(*[40.0] * 5))
    await again.restore(NOW_MS)
    assert remain(await again.build(NOW_MS, ())) == [50.5]


async def test_store_failure_while_persisting_keeps_the_block() -> None:
    class NoSamples(MemoryChainStore):
        def insert_agg_sample(self, sample):  # type: ignore[no-untyped-def]
            raise StorageError("写不进")

    part, _, _ = make_part(clock_at(), NoSamples(), snapshot(120))
    assert (await part.build(NOW_MS, ())).price is not None
