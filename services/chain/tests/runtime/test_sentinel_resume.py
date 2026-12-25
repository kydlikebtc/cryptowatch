"""重启后接着和停机前的那一轮比：短暂停机的变化补报一次，停太久只作基线（P6 规格 4.3）。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from chain.runtime import states
from chain.runtime.sentinel_part import RoundInputs, SentinelPart
from chain.runtime.sentinel_resume import SavedRound, load_resume, pack_round, save_round
from chain.runtime.tuning import DAY_MS, MINUTE_MS
from chain.sentinel import BigTradeWindow, ChainSnapshot, available_kinds, default_registry
from chain.testing import NOW_MS, MemoryChainStore
from contract import CexPositionsBlock, HlPositionsBlock, LiqEstBlock, SentinelEvent, SmartEvent
from contract.samples.cex_sample import build_cex_positions_block
from contract.samples.hl_sample import build_hl_positions_block
from contract.samples.liq_est_sample import build_liq_est_block
from sentinelkit import Candidate, evaluate_rules

from .harness import RULES

CFG = RULES.sentinels
RESUME_MS = 30 * MINUTE_MS
NOTE = "重启后发现"
HL = build_hl_positions_block()
QUIET = HL.model_copy(
    update={"smart_events": (), "liq_events": (), "liq_map": None, "tags": HL.tags}
)
"""没有任何动向、强平与清算地图的 HL 块：拿它当停机前的样子。"""
CEX = build_cex_positions_block()
LIQ = build_liq_est_block()


def smart(ts_ms: int, index: int = 0) -> SmartEvent:
    """一笔够格的开仓。"""
    base = next(e for e in HL.smart_events if e.action == "open")
    return base.model_copy(
        update={
            "id": f"{index:012x}:{ts_ms}", "ts_ms": ts_ms, "is_whale": True, "confirmed": True,
            "delta_usd_m": 80.0, "pos_usd_m": 80.0,
        }
    )  # fmt: skip


def with_smart(*events: SmartEvent) -> HlPositionsBlock:
    return QUIET.model_copy(update={"smart_events": events})


def tilt(label: str) -> CexPositionsBlock:
    consensus = CEX.tilt.consensus.model_copy(update={"label": label})
    return CEX.model_copy(update={"tilt": CEX.tilt.model_copy(update={"consensus": consensus})})


def inputs(
    now_ms: int,
    hl: HlPositionsBlock | None = None,
    cex: CexPositionsBlock | None = None,
    liq_est: LiqEstBlock | None = None,
) -> RoundInputs:
    return RoundInputs(
        now_ms=now_ms, hl=hl, cex=cex, liq_est=liq_est, health=(), hl_enabled=True,
        market_ok=True, leaderboard_last_ok_ms=now_ms, hl_429_10m=0,
    )  # fmt: skip


def snapshot(now_ms: int, cex: CexPositionsBlock, liq_est: LiqEstBlock) -> ChainSnapshot:
    return ChainSnapshot(
        now_ms=now_ms, hl=HL, cex=cex, liq_est=liq_est,
        big_trades_window=BigTradeWindow(0, 0, ()), health=(), magnet_label_rounds=1,
        coverage_low_since_ms=None, leaderboard_last_ok_ms=now_ms, marketdb_bad_since_ms=None,
        hl_429_10m=0,
    )  # fmt: skip


def boot(store: MemoryChainStore) -> tuple[SentinelPart, list[SentinelEvent]]:
    """新启动的一个进程；返回的列表收着它外推的事件。"""
    pushed: list[SentinelEvent] = []
    part = SentinelPart(
        store, CFG, default_registry(), symbol="BTC", big_settle_ms=MINUTE_MS,
        round_gap_ms=3 * MINUTE_MS, channels=("telegram",),
        submit=lambda events: pushed.extend(events),
    )  # fmt: skip
    return part, pushed


def of_rule(store: MemoryChainStore, rule_id: str) -> list[SentinelEvent]:
    return [e for e in store.sentinel_events(0, 2**60) if e.rule_id == rule_id]


def noted(event: SentinelEvent) -> bool:
    return any(line.startswith(NOTE) for line in event.lines)


async def test_a_change_during_a_ten_minute_stop_is_reported_once() -> None:
    store = MemoryChainStore()
    await boot(store)[0].round(inputs(NOW_MS, hl=QUIET))

    back_ms = NOW_MS + 10 * MINUTE_MS
    moved = with_smart(smart(NOW_MS + 4 * MINUTE_MS))
    part, pushed = boot(store)
    await part.round(inputs(back_ms, hl=moved))
    [event] = of_rule(store, "hl_smart_move")
    assert (event.ts_ms, noted(event)) == (back_ms, True)
    assert [e.id for e in pushed] == [event.id]

    await part.round(inputs(back_ms + MINUTE_MS, hl=moved))
    again, pushed_again = boot(store)  # 紧接着又重启一次也不重复
    await again.round(inputs(back_ms + 2 * MINUTE_MS, hl=moved))
    assert of_rule(store, "hl_smart_move") == [event]
    assert pushed_again == []


@pytest.mark.parametrize(("extra_ms", "reported"), [(0, True), (1, False)])
async def test_thirty_minutes_is_the_limit(extra_ms: int, reported: bool) -> None:
    """间隔不超过 30 分钟算接得上，多一毫秒就只作基线。"""
    store = MemoryChainStore()
    await boot(store)[0].round(inputs(NOW_MS, hl=QUIET))
    part, _ = boot(store)
    back_ms = NOW_MS + RESUME_MS + extra_ms
    moved = with_smart(smart(NOW_MS + 5 * MINUTE_MS))
    await part.round(inputs(back_ms, hl=moved))
    await part.round(inputs(back_ms + MINUTE_MS, hl=moved))
    assert bool(of_rule(store, "hl_smart_move")) is reported


async def test_a_clock_that_went_backwards_only_gives_a_baseline() -> None:
    store = MemoryChainStore()
    await boot(store)[0].round(inputs(NOW_MS, hl=QUIET))
    part, _ = boot(store)
    earlier = NOW_MS - 5 * MINUTE_MS
    await part.round(inputs(earlier, hl=with_smart(smart(earlier - MINUTE_MS))))
    assert of_rule(store, "hl_smart_move") == []


async def test_the_very_first_start_only_gives_a_baseline() -> None:
    store = MemoryChainStore()
    part, _ = boot(store)
    await part.round(inputs(NOW_MS, hl=with_smart(smart(NOW_MS - MINUTE_MS))))
    assert of_rule(store, "hl_smart_move") == []


async def test_ordinary_rounds_carry_no_restart_note() -> None:
    store = MemoryChainStore()
    part, _ = boot(store)
    await part.round(inputs(NOW_MS, hl=QUIET))
    next_ms = NOW_MS + MINUTE_MS
    await part.round(inputs(next_ms, hl=with_smart(smart(NOW_MS + 1_000))))
    [event] = of_rule(store, "hl_smart_move")
    assert not noted(event)


async def test_level_rules_are_not_labelled_as_found_after_a_restart() -> None:
    """临近清算档位只看本轮，没有停机前那一轮也会报，不能说成「和停机前对比得出」。"""
    assert HL.liq_map is not None
    assert HL.price is not None
    near = HL.liq_map.model_copy(
        update={
            "bins": (
                HL.liq_map.bins[0].model_copy(
                    update={"px": HL.price + 1, "short_usd_m": 900.0, "long_usd_m": 0.0}
                ),
            )
        }
    )
    store = MemoryChainStore()
    await boot(store)[0].round(inputs(NOW_MS, hl=QUIET))
    walled = QUIET.model_copy(update={"liq_map": near})
    await boot(store)[0].round(inputs(NOW_MS + 5 * MINUTE_MS, hl=walled))
    [event] = of_rule(store, "hl_liq_wall_near")
    assert not noted(event)


async def test_a_slow_block_is_compared_when_it_first_comes_back() -> None:
    """CEX 块重启后要几分钟才有：它第一次出现的那一轮才和停机前的比，中间几轮不能把旧的冲掉。"""
    store = MemoryChainStore()
    await boot(store)[0].round(inputs(NOW_MS, hl=QUIET, cex=tilt("neutral")))
    part, pushed = boot(store)
    for minute in (3, 4, 5):
        await part.round(inputs(NOW_MS + minute * MINUTE_MS, hl=QUIET))
    back_ms = NOW_MS + 6 * MINUTE_MS
    for step in (0, 1):
        await part.round(inputs(back_ms + step * MINUTE_MS, hl=QUIET, cex=tilt("aligned_short")))
    [event] = of_rule(store, "cex_tilt_consensus")
    assert (event.ts_ms, noted(event)) == (back_ms, True)
    assert [e.id for e in pushed if e.rule_id == "cex_tilt_consensus"] == [event.id]


async def test_the_waiting_block_survives_a_second_restart() -> None:
    """CEX 块还没回来就又重启：停机前的那一份继续留着，时刻也不变。"""
    store = MemoryChainStore()
    await boot(store)[0].round(inputs(NOW_MS, hl=QUIET, cex=tilt("neutral")))
    await boot(store)[0].round(inputs(NOW_MS + 3 * MINUTE_MS, hl=QUIET))
    saved = states.load_or_none(store, states.KEY_PREV_ROUND, SavedRound, CFG.rule_version)
    assert saved is not None
    assert saved.cex is not None
    assert (saved.now_ms, saved.cex.round_ms) == (NOW_MS + 3 * MINUTE_MS, NOW_MS)
    await boot(store)[0].round(inputs(NOW_MS + 8 * MINUTE_MS, hl=QUIET, cex=tilt("aligned_short")))
    assert [noted(e) for e in of_rule(store, "cex_tilt_consensus")] == [True]


@pytest.mark.parametrize(("extra_ms", "reported"), [(0, True), (1, False)])
async def test_a_slow_block_that_comes_back_too_late_is_a_baseline(
    extra_ms: int, reported: bool
) -> None:
    """时长按这类数据停机前最后一次出现算，不按重启时刻算。"""
    store = MemoryChainStore()
    await boot(store)[0].round(inputs(NOW_MS, hl=QUIET, cex=tilt("neutral")))
    part, _ = boot(store)
    await part.round(inputs(NOW_MS + 20 * MINUTE_MS, hl=QUIET))
    late_ms = NOW_MS + RESUME_MS + extra_ms
    await part.round(inputs(late_ms, hl=QUIET, cex=tilt("aligned_short")))
    assert bool(of_rule(store, "cex_tilt_consensus")) is reported


async def test_a_swept_band_is_judged_by_its_strength_before_the_stop() -> None:
    """估算带被扫要查「被扫前属于哪个强度」：精简版得留着带，不能只留被扫记录。"""
    row = LIQ.swept[0]
    band = (
        LIQ.profiles[0]
        .bands[0]
        .model_copy(
            update={"side": row.side, "px_lo": row.px, "px_hi": row.px + 50, "strength": "high"}
        )
    )
    profiles = tuple(
        p.model_copy(update={"bands": (band,) if p.id == row.profile else ()}) for p in LIQ.profiles
    )
    before = LIQ.model_copy(update={"swept": (), "profiles": profiles})
    store = MemoryChainStore()
    await boot(store)[0].round(inputs(NOW_MS, hl=QUIET, liq_est=before))
    after = LIQ.model_copy(update={"swept": (row,)})
    await boot(store)[0].round(inputs(NOW_MS + 9 * MINUTE_MS, hl=QUIET, liq_est=after))
    assert [noted(e) for e in of_rule(store, "liq_est_sweep")] == [True]


async def test_an_ongoing_magnet_is_not_announced_again_after_a_restart() -> None:
    """磁力早就站稳了：重启后轮数接着累计，停机前那一轮也已站稳，不算新变化。"""
    store = MemoryChainStore()
    part, _ = boot(store)
    for minute in range(4):
        await part.round(inputs(NOW_MS + minute * MINUTE_MS, hl=HL))
    announced = of_rule(store, "hl_liq_magnet")
    await boot(store)[0].round(inputs(NOW_MS + 10 * MINUTE_MS, hl=HL))
    assert of_rule(store, "hl_liq_magnet") == announced


async def test_a_saved_round_that_no_longer_parses_is_a_baseline() -> None:
    """升级后契约变了、或者内容坏了：当作没有上一轮，这一轮照常跑完。"""
    store = MemoryChainStore()
    await boot(store)[0].round(inputs(NOW_MS, hl=QUIET))
    record = store.load_calc_state(states.KEY_PREV_ROUND)
    assert record is not None
    for payload in ("{", record.payload.replace("as_of_ms", "as_of")):
        store.save_calc_state(replace(record, payload=payload))
        part, _ = boot(store)
        moved = with_smart(smart(NOW_MS + MINUTE_MS))
        await part.round(inputs(NOW_MS + 5 * MINUTE_MS, hl=moved))
        assert of_rule(store, "hl_smart_move") == []


async def test_a_new_rule_version_is_a_baseline() -> None:
    store = MemoryChainStore()
    await boot(store)[0].round(inputs(NOW_MS, hl=QUIET))
    record = store.load_calc_state(states.KEY_PREV_ROUND)
    assert record is not None
    store.save_calc_state(replace(record, rule_version="chain-sentinel-rules-v0"))
    part, _ = boot(store)
    await part.round(inputs(NOW_MS + 5 * MINUTE_MS, hl=with_smart(smart(NOW_MS + MINUTE_MS))))
    assert of_rule(store, "hl_smart_move") == []


def test_slimming_does_not_change_what_the_rules_find() -> None:
    """拿精简版当上一轮，与拿完整的那一轮比，每条规则的候选都相同。"""
    before = snapshot(NOW_MS, tilt("neutral"), LIQ.model_copy(update={"swept": ()}))
    now = replace(snapshot(NOW_MS + MINUTE_MS, CEX, LIQ), magnet_label_rounds=3)
    registry, kinds = default_registry(), available_kinds(now)
    saved = pack_round(before, None)
    store = MemoryChainStore()
    save_round(store, saved, rule_version=CFG.rule_version)
    point = load_resume(
        store, now_ms=now.now_ms, resume_ms=RESUME_MS, rule_version=CFG.rule_version
    )
    assert point is not None

    def found(prev: ChainSnapshot) -> list[Candidate]:
        return evaluate_rules(now, prev, CFG, registry, ts_ms=now.now_ms, available=kinds)

    assert {c.rule_id for c in found(before)} >= {"cex_tilt_consensus", "hl_liq_magnet"}
    assert found(point.before(NOW_MS)) == found(before)


def test_wide_fields_are_not_stored() -> None:
    saved = pack_round(snapshot(NOW_MS, CEX, LIQ), None)
    assert saved.hl is not None
    assert saved.liq_est is not None
    slim = HlPositionsBlock.model_validate_json(saved.hl.body)
    assert (slim.quadrants, slim.cost_bands, slim.data_health) == (None, None, ())
    assert slim.liq_map is not None
    assert slim.liq_map.bins == ()
    assert HL.liq_map is not None
    assert slim.liq_map.magnet == HL.liq_map.magnet
    assert [e.id for e in slim.smart_events] == [e.id for e in HL.smart_events]
    profiles = LiqEstBlock.model_validate_json(saved.liq_est.body).profiles
    assert [(p.bins, p.bands) for p in profiles] == [((), p.bands) for p in LIQ.profiles]


async def test_a_day_long_stop_does_not_flood() -> None:
    """停了一天再起来，72 小时内的动向与强平都是历史状态。"""
    store = MemoryChainStore()
    await boot(store)[0].round(inputs(NOW_MS, hl=QUIET))
    part, pushed = boot(store)
    await part.round(inputs(NOW_MS + DAY_MS, hl=HL, cex=CEX, liq_est=LIQ))
    assert of_rule(store, "hl_smart_move") == of_rule(store, "hl_whale_liq") == []
    assert pushed == []
