"""P2 接进主循环：重建期间 P1 照常出块、九个块的发布与各自的周期、新事件立即发布、

推送出问题不影响主循环、状态落库与重启不重发。计算器与哨兵引擎都是替身。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from contract import RangeBlock, parse_envelope
from market.rules.structure_model import StructureRules
from market.runtime.p2.states import load_meta, load_states
from market.runtime.testing import FakeDvolOptions, ManualClock
from market.storage.repo import MarketRepo

from .conftest import NOW_MS, P2_MAIN_S, P2_SEEDED_MIN, P2_TUNING, Relay, Venues
from .p2_fakes import MIN, T0, FakeCalcs, Outbox, burst, seed_bars

MAIN_S = P2_MAIN_S
SEEDED_MIN = P2_SEEDED_MIN
TUNING = P2_TUNING
P1_MAIN = ["derivatives", "structure", "market", "ladder"]
NINE = ["options", "derivatives", "structure", "market", "range", "pivots", "sentinels",
        "ladder", "macro"]  # fmt: skip
EVERYTHING = (0, 2**60)


async def test_p1_blocks_keep_flowing_while_states_are_rebuilt_in_the_background(
    make: Any, file_repo: MarketRepo, fake: FakeCalcs, relay: Relay, clock: ManualClock,
    structure_rules: StructureRules,
) -> None:  # fmt: skip
    service = make(file_repo, fake, wait=False)

    first = await service.run_cycle()  # 重建在线程里刚开始，本轮不等它
    assert first.ok
    assert list(first.blocks) == ["options", *P1_MAIN, "macro"] == relay.names()
    assert service.p2 is not None
    assert not service.p2.pipeline.ready

    await service.p2.prepare(clock.now_ms(), wait=True)  # 等它做完（线上是之后的某一轮收下）
    clock.advance(MAIN_S * 1000)
    second = await service.run_cycle()
    assert second.ok
    assert list(second.blocks) == ["derivatives", "structure", "market", "range", "pivots",
                                   "sentinels", "ladder"]  # fmt: skip
    assert load_states(file_repo, structure_rules) is not None


async def test_the_pause_limit_follows_the_tuning(
    make: Any, repo: MarketRepo, fake: FakeCalcs
) -> None:
    """「自己中断过」的界与断档补算用同一个：两处不一致，会一处当睡着、另一处当醒着。"""
    service = make(repo, fake, tuning=replace(TUNING, p2_pause_min=9))
    assert service.p2 is not None
    assert service.p2.pipeline.pause_ms == 9 * MIN


async def test_first_ready_cycle_publishes_all_nine_blocks_and_saves_states(
    make: Any, repo: MarketRepo, fake: FakeCalcs, relay: Relay, clock: ManualClock,
    structure_rules: StructureRules, ladder: list[Any], venues: Venues,
) -> None:  # fmt: skip
    outbox = Outbox()
    venues.deribit = FakeDvolOptions("deribit", clock)
    service = make(repo, fake, submit=outbox)

    report = await service.run_cycle()

    assert report.ok
    assert list(report.blocks) == NINE == relay.names()
    cadence = {b["block"]: b["cadence_s"] for b in relay.blocks}
    assert (cadence["range"], cadence["pivots"], cadence["sentinels"]) == (MAIN_S, 900, 60)
    for body in relay.blocks:
        parse_envelope(body["block"], body)  # 契约校验（含 content_hash）
    shown = relay.last("sentinels")["payload"]["events"]
    assert shown  # 重建出来的历史事件进了事件流块……
    assert outbox.batches == []  # ……但一条也没有外推
    stored = repo.sentinel_events(*EVERYTHING)
    assert repo.backfilled_event_ids([e.id for e in stored]) == {e.id for e in stored}

    states = load_states(repo, structure_rules)  # 状态与来历都落库了
    meta = load_meta(repo, structure_rules.rule_version)
    assert states is not None
    assert meta is not None
    assert (meta.history_from_ms, meta.stepped_ms) == (T0, NOW_MS)
    assert ladder[-1] is not None  # 梯度图拿到了 P2 的输入
    assert ladder[-1].range_block == relay_range(relay)
    assert repo.expiry_stats("BTC", NOW_MS, NOW_MS + 1)  # 各交割日痛点记了一笔，供 24h 后对比
    assert venues.binance.called("fetch_klines_htf")[-1][1] == "1w"  # 周线也拉了
    days = [d for d in repo.dvol_points("BTC", 0, NOW_MS) if d.ts_ms % 86_400_000 == 0]
    assert len(days) >= structure_rules.wave.boosters.dvol_days  # DVOL 日度历史进了库


def relay_range(relay: Relay) -> Any:
    return RangeBlock.model_validate(relay.last("range")["payload"])


async def test_a_new_event_publishes_sentinels_at_once_and_goes_to_the_push_queue(
    make: Any, repo: MarketRepo, fake: FakeCalcs, relay: Relay, clock: ManualClock
) -> None:
    outbox = Outbox()
    service = make(repo, fake, submit=outbox)
    await service.run_cycle()  # 九个块全发
    relay.blocks.clear()

    clock.advance(MAIN_S * 1000)
    quiet = await service.run_cycle()
    assert list(quiet.blocks) == ["derivatives", "structure", "market", "range", "ladder"]
    assert outbox.batches == []  # 没有新事件：事件流块等它 60 秒的周期，拐点块等 15 分钟

    clock.advance(MAIN_S * 1000)
    burst(repo, clock.now_ms())
    loud = await service.run_cycle()
    assert "sentinels" in loud.blocks  # 距上次发布才 40 秒，但有新事件就立即发
    assert "pivots" not in loud.blocks
    assert outbox.rules == ["liq_burst"]
    newest = relay.last("sentinels")["payload"]["events"][0]
    assert (newest["rule_id"], newest["ts_ms"]) == ("liq_burst", clock.now_ms())
    assert repo.backfilled_event_ids([newest["id"]]) == frozenset()

    clock.advance(MAIN_S * 1000)
    after = await service.run_cycle()
    assert "sentinels" not in after.blocks  # 同一件事不再触发（去重），周期从刚才那次重新算
    assert outbox.rules == ["liq_burst"]

    clock.advance(2 * MAIN_S * 1000)
    assert "sentinels" in (await service.run_cycle()).blocks  # 到周期了照常发


async def test_pivots_block_follows_its_own_cadence(
    make: Any, repo: MarketRepo, fake: FakeCalcs, clock: ManualClock
) -> None:
    service = make(repo, fake)
    assert "pivots" in (await service.run_cycle()).blocks
    for _ in range(3):
        clock.advance(MAIN_S * 1000)
        assert "pivots" not in (await service.run_cycle()).blocks
    clock.advance(900 * 1000)
    assert "pivots" in (await service.run_cycle()).blocks


async def test_a_broken_push_queue_never_reaches_the_main_loop(
    make: Any, repo: MarketRepo, fake: FakeCalcs, clock: ManualClock
) -> None:
    outbox = Outbox(broken=True)
    service = make(repo, fake, submit=outbox)
    await service.run_cycle()
    clock.advance(MAIN_S * 1000)
    burst(repo, clock.now_ms())

    report = await service.run_cycle()

    assert len(outbox.batches) == 1  # 交过去了，那边抛了异常
    assert report.ok  # 主循环照常：块都算了、都发了
    assert "sentinels" in report.blocks


async def test_restart_resumes_from_saved_states_and_resends_nothing(
    make: Any, repo: MarketRepo, fake: FakeCalcs, clock: ManualClock,
    structure_rules: StructureRules,
) -> None:  # fmt: skip
    before = Outbox()
    service = make(repo, fake, submit=before)
    await service.run_cycle()
    clock.advance(MAIN_S * 1000)
    burst(repo, clock.now_ms())
    await service.run_cycle()
    assert before.rules == ["liq_burst"]
    stored = repo.sentinel_events(*EVERYTHING)
    assert service.p2 is not None
    await service.p2.aclose()

    clock.advance(3 * MAIN_S * 1000)  # 进程重启，过了一分钟
    after = Outbox()
    fresh_fake = FakeCalcs(structure_rules)
    restarted = make(repo, fresh_fake, submit=after, seed=False)
    report = await restarted.run_cycle()

    assert report.ok
    assert "sentinels" in report.blocks
    assert after.batches == []  # 重启不重发
    assert [e.id for e in repo.sentinel_events(*EVERYTHING)] == [e.id for e in stored]
    assert fresh_fake.calls["advance:4h"] <= 4  # 是从库里的状态接着算，不是从头重建
    assert restarted.p2 is not None
    meta = restarted.p2.pipeline.meta
    assert meta is not None
    assert (meta.history_from_ms, meta.stepped_ms) == (T0, clock.now_ms())


async def test_events_from_a_short_outage_are_still_pushed_after_the_restart(
    make: Any, repo: MarketRepo, fake: FakeCalcs, clock: ManualClock,
    structure_rules: StructureRules,
) -> None:  # fmt: skip
    service = make(repo, fake)
    await service.run_cycle()
    assert service.p2 is not None
    await service.p2.aclose()
    known = {e.id for e in repo.sentinel_events(*EVERYTHING)}

    # 停了五小时；这期间的行情由回补填进库里，其中第二个与最后一个小时放量（假规则：各出一个背离）
    gap = 300
    spikes = (*range(SEEDED_MIN + 60, SEEDED_MIN + 120), *range(SEEDED_MIN + 240, SEEDED_MIN + gap))
    seed_bars(repo, gap, start=SEEDED_MIN, spike_at=spikes)
    clock.advance(gap * MIN)
    outbox = Outbox()
    restarted = make(repo, FakeCalcs(structure_rules), submit=outbox, seed=False)
    report = await restarted.run_cycle()

    assert report.ok
    missed = [e for e in repo.sentinel_events(*EVERYTHING) if e.id not in known]
    recent_ms = clock.now_ms() - TUNING.p2_catchup_gap_min * MIN
    pushed = [event for batch in outbox.batches for event in batch]
    assert "cvd_divergence" in {e.rule_id for e in pushed}  # 刚发生的：补算出来照常外推
    assert [e.id for e in pushed] == [e.id for e in missed if e.ts_ms >= recent_ms]
    older = {e.id for e in missed if e.ts_ms < recent_ms}
    assert older  # 停机期间更早的那些只落库
    assert repo.backfilled_event_ids([e.id for e in missed]) == older
