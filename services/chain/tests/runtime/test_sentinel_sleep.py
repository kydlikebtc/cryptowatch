"""电脑睡着又醒来：旧成交不当成刚发生，空块不算有数据，没去取不算取不到（2026-12-25 实测到过）。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

import pytest

from chain.rules.outcomes import load_chain_outcome_rules
from chain.runtime.counters import SentinelCounters
from chain.runtime.outcomes_part import OutcomesPart
from chain.runtime.sentinel_part import RoundInputs, SentinelPart
from chain.runtime.tuning import HOUR_MS, MINUTE_MS
from chain.sentinel import FillSpan, default_registry, is_late
from chain.testing import (
    NOW_MS,
    FakeMarketReader,
    ManualClock,
    MemoryChainStore,
    make_account,
    make_ctx,
    make_fill,
    make_position,
    make_position_cur,
)
from chain.universe import AccountObservation
from contract import HlLiqEvent, HlPositionsBlock, MoveAction, SentinelEvent, SmartEvent
from contract.samples.hl_sample import build_hl_positions_block

from .harness import RULES, A, FakePublisher, clock_at, make_app, make_sources, settle

CFG = RULES.sentinels
GAP_MS = 3 * MINUTE_MS
HL = build_hl_positions_block()
QUIET = HL.model_copy(update={"smart_events": (), "liq_events": (), "liq_map": None})
BLANK = QUIET.model_copy(
    update={"price": None, "coverage": HL.coverage.model_copy(update={"pct": None})}
)
"""睡眠中短暂唤醒的那几轮：连不上网，价格与覆盖率都没有。"""


def liq(found_ms: int, usd_m: float = 2.0) -> HlLiqEvent:
    base = HL.liq_events[0]
    return base.model_copy(
        update={"id": f"{base.addr_id}:{found_ms}", "ts_ms": found_ms, "ntl_usd_m": usd_m}
    )


def with_liqs(*events: HlLiqEvent, base: HlPositionsBlock = QUIET) -> HlPositionsBlock:
    return base.model_copy(update={"liq_events": events})


def moved(
    tid: int, ts_ms: int, *, action: MoveAction = "open", confirmed: bool = True
) -> SmartEvent:
    """鲸鱼的一笔多头动作，金额够得上两条聪明钱规则的门槛。"""
    base = next(e for e in HL.smart_events if e.action == "open")
    update = {
        "id": f"{base.addr_id}:{tid}", "ts_ms": ts_ms, "action": action, "is_whale": True,
        "confirmed": confirmed, "delta_usd_m": 80.0, "pos_usd_m": 80.0,
    }  # fmt: skip
    return base.model_copy(update=update)


def with_moves(*events: SmartEvent) -> HlPositionsBlock:
    return QUIET.model_copy(update={"smart_events": events})


@dataclass
class Desk:
    """一个进程的哨兵；`spans` 相当于 `LiqWatcher` 记着的成交时刻。"""

    store: MemoryChainStore = field(default_factory=MemoryChainStore)
    spans: Mapping[str, FillSpan] = field(default_factory=dict)
    pushed: list[SentinelEvent] = field(default_factory=list)
    part: SentinelPart = field(init=False)

    def __post_init__(self) -> None:
        self.restart()

    def restart(self) -> None:
        """换一个新进程：内存全清。"""
        self.spans = {}
        self.part = SentinelPart(
            self.store, CFG, default_registry(), symbol="BTC", big_settle_ms=MINUTE_MS,
            round_gap_ms=GAP_MS, fill_spans=lambda: self.spans, channels=("telegram",),
            submit=lambda events: self.pushed.extend(events),
        )  # fmt: skip

    async def at(self, now_ms: int, hl: HlPositionsBlock | None = QUIET, **changes: Any) -> None:
        inputs = RoundInputs(
            now_ms=now_ms, hl=hl, cex=None, liq_est=None, health=(), hl_enabled=True,
            market_ok=True, leaderboard_last_ok_ms=now_ms, hl_429_10m=0,
        )  # fmt: skip
        await self.part.round(replace(inputs, **changes))

    async def minutes(self, start_ms: int, count: int, **changes: Any) -> int:
        """照常每分钟一轮；返回最后一轮的时刻。"""
        for minute in range(count):
            await self.at(start_ms + minute * MINUTE_MS, **changes)
        return start_ms + (count - 1) * MINUTE_MS

    def found(self, rule_id: str) -> list[SentinelEvent]:
        return [e for e in self.store.sentinel_events(0, 2**60) if e.rule_id == rule_id]

    def keys(self, rule_id: str = "chain_data_health") -> list[str]:
        return [e.dedup_key.split(":", 1)[1] for e in self.found(rule_id)]


@pytest.fixture
def desk() -> Desk:
    return Desk()


# ---------------------------------------------------------------- 迟到的强平
async def awake_again(desk: Desk, last_fill_ago_ms: int) -> tuple[HlLiqEvent, int]:
    """正常 → 睡两个多小时 → 醒来第二轮（已经不静默了）才确认一条强平。"""
    await desk.minutes(NOW_MS, 3)
    woke_ms = NOW_MS + 143 * MINUTE_MS
    await desk.at(woke_ms)
    now_ms = woke_ms + MINUTE_MS
    event = liq(now_ms - 20_000)
    last_ms = now_ms - last_fill_ago_ms
    desk.spans = {event.id: FillSpan(last_ms - 50 * MINUTE_MS, last_ms)}
    await desk.at(now_ms, with_liqs(event))
    return event, now_ms


async def test_an_overnight_liquidation_is_recorded_but_not_pushed(desk: Desk) -> None:
    event, now_ms = await awake_again(desk, 31 * MINUTE_MS)
    [found] = desk.found("hl_whale_liq")
    assert found.dedup_key == f"hl_whale_liq:{event.id}:late"
    assert "实际强平在" in found.lines[1]
    assert desk.pushed == []
    [delivery] = desk.store.deliveries_for([found.id])
    assert (delivery.channel, delivery.status) == ("telegram", "skipped")
    assert "迟到" in str(delivery.error)
    assert found.ts_ms == now_ms


async def test_a_liquidation_within_the_push_window_is_pushed_with_its_times(desk: Desk) -> None:
    event, _ = await awake_again(desk, 13 * MINUTE_MS)
    [found] = desk.pushed
    assert found.dedup_key == f"hl_whale_liq:{event.id}"
    assert "实际强平在" in found.lines[1]


async def test_an_ordinary_liquidation_is_pushed_word_for_word_as_before(desk: Desk) -> None:
    """几秒发现、两分钟后才确认：与不知道成交时刻时逐字相同。"""
    unaware = Desk()
    now_ms = NOW_MS + 5 * MINUTE_MS
    event = liq(now_ms - 2 * MINUTE_MS)
    for one in (desk, unaware):
        await one.minutes(NOW_MS, 5)
    desk.spans = {event.id: FillSpan(event.ts_ms - 40_000, event.ts_ms - 8_000)}
    for one in (desk, unaware):
        await one.at(now_ms, with_liqs(event))
    assert desk.pushed == unaware.pushed != []


async def test_cold_data_and_lateness_give_different_reasons(desk: Desk) -> None:
    """醒来第一轮：一条是昨夜的，一条是刚刚的。两条都不外推，原因不同。"""
    await desk.at(NOW_MS)
    now_ms = NOW_MS + 2 * HOUR_MS
    old, new = liq(now_ms - 20_000), liq(now_ms - 10_000, 3.0)
    desk.spans = {
        old.id: FillSpan(now_ms - 90 * MINUTE_MS, now_ms - 80 * MINUTE_MS),
        new.id: FillSpan(now_ms - 12_000, now_ms - 12_000),
    }
    await desk.at(now_ms, with_liqs(new, old))
    reasons = {
        is_late(e.dedup_key): desk.store.deliveries_for([e.id])[0].error
        for e in desk.found("hl_whale_liq")
    }
    assert "迟到" in str(reasons[True])
    assert "刚出现" in str(reasons[False])
    assert desk.pushed == []


async def test_the_same_liquidation_is_never_reported_twice_under_the_other_key(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """事件已经落库、存计数时失败，紧接着又重启：成交时刻丢了，键上的标记没了，也不能再报一遍。"""
    await desk.minutes(NOW_MS, 3)
    now_ms = NOW_MS + 3 * MINUTE_MS
    event = liq(now_ms - 20_000)
    desk.spans = {event.id: FillSpan(now_ms - 2 * HOUR_MS, now_ms - HOUR_MS)}

    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("磁盘满")

    with monkeypatch.context() as patch:
        patch.setattr(desk.store, "save_calc_state", broken, raising=False)
        with pytest.raises(RuntimeError):
            await desk.at(now_ms, with_liqs(event))
    assert len(desk.found("hl_whale_liq")) == 1

    desk.restart()
    await desk.at(now_ms + MINUTE_MS, with_liqs(event))
    assert [is_late(e.dedup_key) for e in desk.found("hl_whale_liq")] == [True]
    assert desk.pushed == []


async def test_a_move_confirmed_after_the_sleep_is_not_pushed(desk: Desk) -> None:
    """睡前刚成交、还没轮询确认的开仓，醒来才确认：不是新消息。"""
    traded_ms = NOW_MS + 2 * MINUTE_MS - 5_000
    pending = with_moves(moved(77, traded_ms, confirmed=False))
    await desk.minutes(NOW_MS, 2)
    await desk.at(NOW_MS + 2 * MINUTE_MS, pending)
    woke_ms = NOW_MS + 2 * HOUR_MS
    await desk.at(woke_ms, pending)
    await desk.at(woke_ms + MINUTE_MS, with_moves(moved(77, traded_ms)))
    [found] = desk.found("hl_smart_move")
    assert is_late(found.dedup_key)
    assert desk.pushed == []


# ---------------------------------------------------------------- 迟到的不挤占按时的
async def test_a_night_of_liquidations_does_not_use_up_the_hour(desk: Desk) -> None:
    """隔夜大跌，醒来几轮里确认的旧强平记满了每小时上限：随后真的新强平照样报、照样推。"""
    limits = CFG.engine
    await desk.minutes(NOW_MS, 3)
    now_ms = NOW_MS + 8 * HOUR_MS
    await desk.at(now_ms)
    old: list[HlLiqEvent] = []
    while len(old) <= limits.max_per_hour:
        now_ms += MINUTE_MS
        old += [liq(now_ms - 10_000 - n) for n in range(limits.max_per_round)]
        desk.spans = {e.id: FillSpan(NOW_MS + HOUR_MS, NOW_MS + 2 * HOUR_MS) for e in old}
        await desk.at(now_ms, with_liqs(*old))
    recorded = desk.found("hl_whale_liq")
    assert len(recorded) == limits.max_per_hour  # 只作记录的自己仍受上限管
    assert all(is_late(e.dedup_key) for e in recorded)
    fresh = liq(now_ms + 50_000, 3.0)
    await desk.at(now_ms + MINUTE_MS, with_liqs(*old, fresh))
    assert [e.dedup_key for e in desk.pushed] == [f"hl_whale_liq:{fresh.id}"]


async def test_late_ones_do_not_crowd_out_a_new_one_in_the_same_round(desk: Desk) -> None:
    await desk.minutes(NOW_MS, 3)
    now_ms = NOW_MS + 8 * HOUR_MS
    await desk.at(now_ms)
    now_ms += MINUTE_MS
    old = [liq(now_ms - 10_000 - n) for n in range(CFG.engine.max_per_round)]
    desk.spans = {e.id: FillSpan(NOW_MS + HOUR_MS, NOW_MS + 2 * HOUR_MS) for e in old}
    fresh = liq(now_ms - 5_000)
    await desk.at(now_ms, with_liqs(*old, fresh))
    assert [e.dedup_key for e in desk.pushed] == [f"hl_whale_liq:{fresh.id}"]
    assert sum(is_late(e.dedup_key) for e in desk.found("hl_whale_liq")) == len(old)


async def test_late_ones_only_take_what_the_new_ones_leave(desk: Desk) -> None:
    """按时的先占名额，同一轮里已经占满一小时的，迟到的就不再记：总量仍不超过每小时上限。"""
    limits = CFG.engine
    now_ms = await desk.minutes(NOW_MS, 3)
    known: list[HlLiqEvent] = []
    while len(known) < limits.max_per_hour:
        now_ms += MINUTE_MS
        known += [liq(now_ms - 5_000 - n) for n in range(limits.max_per_round)]
        old = liq(now_ms - 30_000)
        desk.spans = {old.id: FillSpan(now_ms - 2 * HOUR_MS, now_ms - HOUR_MS)}
        shown = [*known, old] if len(known) >= limits.max_per_hour else known
        await desk.at(now_ms, with_liqs(*shown))
    assert len(desk.pushed) == len(desk.found("hl_whale_liq")) == limits.max_per_hour


async def added_before_the_sleep(desk: Desk) -> tuple[SmartEvent, int]:
    """睡前成交、醒来还没确认的一笔加仓，与醒来那一轮的时刻。"""
    traded_ms = NOW_MS + 100_000
    pending = with_moves(moved(1, traded_ms, action="add", confirmed=False))
    await desk.at(NOW_MS + 2 * MINUTE_MS, pending)
    woke_ms = NOW_MS + 2 * HOUR_MS
    await desk.at(woke_ms, pending)
    return moved(1, traded_ms, action="add"), woke_ms


async def test_a_late_add_does_not_hold_down_a_new_one(desk: Desk) -> None:
    """迟到的加仓只作记录，不占同方向一小时的冷却。"""
    late, woke_ms = await added_before_the_sleep(desk)
    last_ms = await desk.minutes(woke_ms + MINUTE_MS, 10, hl=with_moves(late))
    fresh = moved(2, last_ms + 55_000, action="add")
    await desk.at(last_ms + MINUTE_MS, with_moves(late, fresh))
    keys = [e.dedup_key for e in desk.found("hl_smart_adjust")]
    assert keys == [f"hl_smart_adjust:{late.id}:late", f"hl_smart_adjust:{fresh.id}"]
    assert [e.dedup_key for e in desk.pushed] == keys[1:]


async def test_a_new_add_still_holds_down_a_late_one(desk: Desk) -> None:
    """反过来，按时的照旧压住随后才确认的：迟到的不能绕过冷却刷屏。"""
    late, woke_ms = await added_before_the_sleep(desk)
    pending = late.model_copy(update={"confirmed": False})
    fresh = moved(2, woke_ms + 55_000, action="add")
    await desk.at(woke_ms + MINUTE_MS, with_moves(pending, fresh))
    await desk.at(woke_ms + 2 * MINUTE_MS, with_moves(late, fresh))
    keys = [e.dedup_key for e in desk.found("hl_smart_adjust")]
    assert keys == [f"hl_smart_adjust:{fresh.id}"]


# ---------------------------------------------------------------- 事后表现
def outcomes(store: MemoryChainStore) -> OutcomesPart:
    return OutcomesPart(
        store, FakeMarketReader(ManualClock(NOW_MS)), load_chain_outcome_rules(None), symbol="BTC",
        sentinel_version=CFG.rule_version, giveup_hold_ms=HOUR_MS,
    )  # fmt: skip


async def test_late_events_are_never_scored_even_after_a_restart(desk: Desk) -> None:
    _, now_ms = await awake_again(desk, 45 * MINUTE_MS)
    fresh = liq(now_ms + 30_000, 5.0)
    desk.spans = {fresh.id: FillSpan(now_ms + 20_000, now_ms + 21_000)}
    await desk.at(now_ms + MINUTE_MS, with_liqs(fresh))
    [on_time] = [e for e in desk.found("hl_whale_liq") if not is_late(e.dedup_key)]
    for _ in range(2):  # 第二次相当于重启：内存清空，从头扫描整张事件表
        outcomes(desk.store).build(now_ms + 2 * MINUTE_MS)
        registered = {e.event_id for e in desk.store.outcome_events(CFG.rule_version)}
        assert registered == {on_time.id}


# ---------------------------------------------------------------- 空块
async def test_blank_blocks_do_not_keep_the_data_warm(desk: Desk) -> None:
    """睡眠中每隔一会儿醒来一轮空块：真正有数据的第一轮仍算「刚出现」，不外推。"""
    last_ms = await desk.minutes(NOW_MS, 3)
    for ago in (6, 21, 35):
        await desk.at(last_ms + ago * MINUTE_MS, BLANK)
    woke_ms = last_ms + 45 * MINUTE_MS
    await desk.at(woke_ms, with_liqs(liq(woke_ms - 5_000)))
    assert len(desk.found("hl_whale_liq")) == 1
    assert desk.pushed == []
    event = liq(woke_ms + 50_000, 4.0)
    await desk.at(woke_ms + MINUTE_MS, with_liqs(event))
    assert [e.dedup_key for e in desk.pushed] == [f"hl_whale_liq:{event.id}"]


@pytest.mark.parametrize("missing", ["price", "coverage"])
async def test_half_blank_blocks_do_not_count_either(desk: Desk, missing: str) -> None:
    await desk.at(NOW_MS, QUIET.model_copy(update={missing: getattr(BLANK, missing)}))
    now_ms = NOW_MS + MINUTE_MS
    await desk.at(now_ms, with_liqs(liq(now_ms - 5_000)))
    assert len(desk.found("hl_whale_liq")) == 1
    assert desk.pushed == []


async def test_a_liquidation_confirmed_in_a_blank_round_is_not_lost(desk: Desk) -> None:
    """没有价格的那一轮恰好确认了一条：照样求值、照样推，下一轮不重复。"""
    last_ms = await desk.minutes(NOW_MS, 3)
    now_ms = last_ms + MINUTE_MS
    event = liq(now_ms - 5_000)
    await desk.at(now_ms, with_liqs(event, base=BLANK))
    await desk.at(now_ms + MINUTE_MS, with_liqs(event))
    assert [e.ts_ms for e in desk.found("hl_whale_liq")] == [now_ms]
    assert [e.ts_ms for e in desk.pushed] == [now_ms]


# ---------------------------------------------------------------- 「持续多久」
LIMIT_MS = round(CFG.rule("chain_data_health").param("leaderboard_max_age_h") * HOUR_MS)


async def test_a_sleeping_machine_does_not_blame_the_leaderboard(desk: Desk) -> None:
    """睡前两个半小时取成功过；睡眠中每十分钟醒一轮、什么都没去取。"""
    ok_ms = NOW_MS - 150 * MINUTE_MS
    last_ms = await desk.minutes(NOW_MS, 3, leaderboard_last_ok_ms=ok_ms)
    for step in range(1, 15):
        await desk.at(last_ms + step * 10 * MINUTE_MS, BLANK, leaderboard_last_ok_ms=ok_ms)
    assert desk.keys() == []
    woke_ms = last_ms + 140 * MINUTE_MS  # 醒来之后一直取不到：从醒来起算，满原来的门槛照报
    end_ms = await desk.minutes(
        woke_ms + MINUTE_MS, LIMIT_MS // MINUTE_MS - 1, leaderboard_last_ok_ms=ok_ms
    )
    assert desk.keys() == []
    await desk.at(end_ms + MINUTE_MS, leaderboard_last_ok_ms=ok_ms)
    assert desk.keys() == ["leaderboard"]


async def test_the_restarted_leaderboard_clock_survives_a_quick_restart(desk: Desk) -> None:
    ok_ms = NOW_MS - 170 * MINUTE_MS
    await desk.at(NOW_MS, leaderboard_last_ok_ms=ok_ms)
    woke_ms = NOW_MS + 10 * MINUTE_MS
    await desk.at(woke_ms, leaderboard_last_ok_ms=ok_ms)
    desk.restart()
    await desk.minutes(woke_ms + MINUTE_MS, 20, leaderboard_last_ok_ms=None)
    assert desk.keys() == []


async def test_a_success_after_the_sleep_takes_over_the_clock(desk: Desk) -> None:
    ok_ms = NOW_MS - HOUR_MS
    await desk.at(NOW_MS, leaderboard_last_ok_ms=ok_ms)
    woke_ms = NOW_MS + 10 * MINUTE_MS
    await desk.at(woke_ms, leaderboard_last_ok_ms=ok_ms)
    again_ms = woke_ms + 30_000
    await desk.at(woke_ms + MINUTE_MS, leaderboard_last_ok_ms=again_ms)
    assert counters(desk).leaderboard_since_ms == again_ms


async def test_coverage_and_market_db_are_not_blamed_on_the_sleep(desk: Desk) -> None:
    """2026-12-25 08:45 的两条误报：「已持续 14 分钟」其实是睡着了。"""
    last_ms = await desk.minutes(NOW_MS, 3)
    for ago in (5, 20, 102, 142):
        await desk.at(last_ms + ago * MINUTE_MS, BLANK, market_ok=False)
    assert desk.keys() == []


async def test_real_outages_are_still_reported_at_the_original_limits(desk: Desk) -> None:
    last_ms = await desk.minutes(NOW_MS, 3)
    await desk.at(last_ms + 20 * MINUTE_MS, BLANK, market_ok=False)
    since_ms = last_ms + 20 * MINUTE_MS
    await desk.minutes(since_ms + MINUTE_MS, 11, hl=BLANK, market_ok=False)
    assert desk.keys() == ["market_db", "coverage"]
    bad, low = desk.found("chain_data_health")
    assert (bad.ts_ms - since_ms, low.ts_ms - since_ms) == (6 * MINUTE_MS, 10 * MINUTE_MS)


@pytest.mark.parametrize(("gap_ms", "kept"), [(GAP_MS, True), (GAP_MS + 1, False)])
async def test_a_slow_round_is_not_a_sleep(desk: Desk, gap_ms: int, kept: bool) -> None:
    await desk.at(NOW_MS, BLANK)
    await desk.at(NOW_MS + gap_ms, BLANK)
    assert (counters(desk).coverage_low_since_ms == NOW_MS) is kept


async def test_a_clock_that_once_ran_ahead_does_not_mute_the_leaderboard(
    desk: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    """时钟快了一天又校正回来：起点不能停在未来，之后真的取不到仍按原门槛报。"""
    caplog.set_level("INFO")
    ok_ms = NOW_MS - 30_000
    last_ms = await desk.minutes(NOW_MS, 3, leaderboard_last_ok_ms=ok_ms)
    await desk.at(last_ms + 24 * HOUR_MS, leaderboard_last_ok_ms=ok_ms)
    last_ms = await desk.minutes(last_ms + MINUTE_MS, 30, leaderboard_last_ok_ms=ok_ms)
    assert [r.getMessage() for r in caplog.records].count("sentinel_clock_stepped_back") == 1
    again_ms = last_ms + MINUTE_MS
    end_ms = await desk.minutes(again_ms, LIMIT_MS // MINUTE_MS, leaderboard_last_ok_ms=again_ms)
    assert desk.keys() == []
    await desk.at(end_ms + MINUTE_MS, leaderboard_last_ok_ms=again_ms)
    assert desk.keys() == ["leaderboard"]


async def test_a_clock_that_once_ran_ahead_does_not_make_cold_data_look_warm(desk: Desk) -> None:
    """时钟快着的时候见过数据，校正回来先断了 40 分钟：恢复后的第一轮仍算「刚出现」，不外推。"""
    await desk.at(NOW_MS + 24 * HOUR_MS)
    await desk.minutes(NOW_MS, 40, hl=BLANK)
    woke_ms = NOW_MS + 40 * MINUTE_MS
    await desk.at(woke_ms, with_liqs(liq(woke_ms - 5_000)))
    assert len(desk.found("hl_whale_liq")) == 1
    event = liq(woke_ms + 50_000, 4.0)
    await desk.at(woke_ms + MINUTE_MS, with_liqs(event))
    pushed = [e.dedup_key for e in desk.pushed if e.rule_id == "hl_whale_liq"]
    assert pushed == [f"hl_whale_liq:{event.id}"]


def counters(desk: Desk) -> SentinelCounters:
    memory = desk.part._memory
    assert memory is not None
    return memory.counters


# ---------------------------------------------------------------- 整条链路
async def test_the_real_wiring_carries_fill_times_to_the_rule() -> None:
    """从查询发现仓位没了，到查成交、确认、出块、判迟到：用真的装配函数走一遍。"""
    clock, store = clock_at(), MemoryChainStore()
    sources = make_sources(clock)
    app = make_app(clock, store, FakePublisher(), sources=sources)
    hl = app.service.parts.hl
    assert hl is not None
    assert sources.hl is not None
    await app.service.fast_round()

    clock.advance(2 * HOUR_MS)
    now_ms = clock.now_ms()
    filled = [now_ms - 70 * MINUTE_MS, now_ms - 40 * MINUTE_MS]
    sources.hl.info.fills_by_address[A] = tuple(  # type: ignore[attr-defined]
        make_fill(1, tid, "sell", 30, 60, ts_ms=ts_ms, liq_user=A, liq_method="market")
        for tid, ts_ms in enumerate(filled, start=1)
    )
    held = make_position(1, 60, liq_price=96_000.0, ts_ms=NOW_MS)
    await hl.sink.on_account(
        AccountObservation(
            make_position_cur(1, held, ts_ms=NOW_MS), make_account(1, ts_ms=now_ms),
            make_position_cur(1, ts_ms=now_ms), "poll", make_ctx().mark_price, 95_500.0, 97_500.0,
        )
    )  # fmt: skip
    await settle()
    assert list(hl.liq.fill_spans.values()) == [FillSpan(*filled)]
    await app.service.fast_round()
    [found] = [e for e in store.sentinel_events(0, 2**60) if e.rule_id == "hl_whale_liq"]
    assert is_late(found.dedup_key)


async def test_the_real_wiring_knows_a_slow_round_from_a_sleep() -> None:
    """中断的界由装配函数按周期给出：每分钟一轮、偶尔慢一轮都照常累计，隔了四分钟才重新算。"""
    clock, store = clock_at(), MemoryChainStore()
    sources = make_sources(clock)
    app = make_app(clock, store, FakePublisher(), sources=sources)

    async def rounds(count: int, gap_ms: int = MINUTE_MS) -> None:
        for _ in range(count):
            clock.advance(gap_ms)
            await app.service.fast_round()

    def reported() -> list[int]:
        found = store.sentinel_events(0, 2**60)
        return [e.ts_ms for e in found if e.dedup_key == "chain_data_health:market_db"]

    limit_min = round(CFG.rule("chain_data_health").param("marketdb_bad_min"))
    await app.service.fast_round()
    sources.market.broken = True  # type: ignore[attr-defined]
    await rounds(3)
    await rounds(1, 4 * MINUTE_MS)  # 这段时间没有人在看，从这一轮重新算
    since_ms = clock.now_ms()
    await rounds(1, 2 * MINUTE_MS)
    await rounds(limit_min - 2)
    assert reported() == []
    await rounds(1)
    assert reported() == [since_ms + (limit_min + 1) * MINUTE_MS]
