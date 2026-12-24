"""一轮 P2：各部分隔离、省掉不必要的重算、快照沿用、成交量分布只在需要时算、事件簿去重。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from contract import SentinelEvent, sentinel_event_id
from market.calc.types_p2 import BoosterInputs
from market.calc.wave import build_boosters
from market.domain import DvolPoint
from market.domain_p2 import BarAgg
from market.rules.structure_model import StructureRules
from market.runtime.p2.events import (
    MemoryEventLog,
    StoreEventLog,
    recent_events,
    sentinel_round,
)
from market.runtime.p2.frames import Frame
from market.runtime.p2.history import History, HistoryParams, load_history
from market.runtime.p2.runner import Runner, step_times, walk
from market.runtime.p2.snapshot import NO_EXTRAS, snapshot_days
from market.runtime.p2.states import P2States, init_states
from market.runtime.p2.step import PART_DIVERGENCE, PART_PIVOTS, PART_STRUCTURE, Stepper
from market.sentinel.types import Candidate, EngineCfg
from market.storage.repo import MarketRepo

from .p2_fakes import DAY, HOUR, MIN, T0, FakeCalcs, seed_bars

MINUTES = 2 * 1440
END = T0 + MINUTES * MIN
STEP = 15 * MIN


def history(repo: MarketRepo, rules: StructureRules, *, spike: range = range(0)) -> History:
    seed_bars(repo, MINUTES, spike_at=spike)
    params = HistoryParams(end_ms=END + 1, price_fresh_ms=5 * MIN, dvol_stale_ms=HOUR)
    return load_history(repo, rules, "BTC", params)


def event(key: str, ts_ms: int, rule_id: str = "box_breakout") -> SentinelEvent:
    return SentinelEvent(
        id=sentinel_event_id(key, ts_ms), ts_ms=ts_ms, cat="structure", rule_id=rule_id,
        rule_version="v", dir=1, severity="warn", price=97_000.0, title="标题", lines=("一行",),
        context=None, kv=(), dedup_key=key,
    )  # fmt: skip


# ---------------------------------------------------------------- Stepper
def test_a_failing_part_is_isolated_and_retried_next_step(
    repo: MarketRepo, structure_rules: StructureRules, fake: FakeCalcs
) -> None:
    frames = history(repo, structure_rules)
    stepper = Stepper(fake.calcs(), structure_rules)
    start = init_states(fake.calcs(), structure_rules)
    fake.broken = {"step_zigzag:mid", "step_divergence"}

    states, out = stepper.step(start, frames.frame(T0 + DAY), isolate=True)
    assert out.failed == (PART_PIVOTS, PART_DIVERGENCE)
    assert (out.pivots, out.divergences) == (None, None)
    assert out.range_block(structure_rules.rule_version) is not None
    assert out.traps == ()
    assert states.zigzag == start.zigzag  # 失败的部分状态原地不动（不留半截）
    assert states.divergence == start.divergence
    assert states.box_4h.range.cursor_ms == T0 + DAY - 4 * HOUR

    with pytest.raises(RuntimeError, match="step_zigzag:mid"):
        stepper.step(start, frames.frame(T0 + DAY), isolate=False)

    fake.broken = set()
    states, out = stepper.step(states, frames.frame(T0 + DAY + STEP), isolate=True)
    assert out.failed == ()
    assert out.pivots is not None
    assert states.zigzag[0].cursor_ms == T0 + DAY - 4 * HOUR  # 补上了之前欠的


def test_structure_failure_leaves_no_range_block(
    repo: MarketRepo, structure_rules: StructureRules, fake: FakeCalcs
) -> None:
    frames = history(repo, structure_rules)
    fake.broken = {"build_boosters"}
    stepper = Stepper(fake.calcs(), structure_rules)
    _, out = stepper.step(
        init_states(fake.calcs(), structure_rules), frames.frame(T0 + DAY), isolate=True
    )
    assert out.failed == (PART_STRUCTURE,)
    assert out.range_block(structure_rules.rule_version) is None
    assert out.pivots is not None


def test_boosters_and_traps_are_only_recomputed_when_their_bars_close(
    repo: MarketRepo, structure_rules: StructureRules, fake: FakeCalcs
) -> None:
    frames = history(repo, structure_rules)
    stepper = Stepper(fake.calcs(), structure_rules)
    states = init_states(fake.calcs(), structure_rules)
    venues = structure_rules.traps.venues

    oi_reads: list[str] = []

    def frame_at(t_ms: int) -> Frame:
        frame = frames.frame(t_ms)

        def counted(venue: Any) -> Any:
            oi_reads.append(venue)
            return frame.oi(venue)

        return replace(frame, oi=counted)

    for offset in (0, STEP, 2 * STEP, 3 * STEP):  # 同一个小时里的四步
        states, _ = stepper.step(states, frame_at(T0 + 8 * HOUR + offset), isolate=False)
    assert fake.calls["build_boosters"] == 1
    assert [fake.calls[f"step_traps:{v}"] for v in venues] == [1] * len(venues)
    assert len(oi_reads) == len(venues)  # 没有新的 4H 条就不再读 OI

    states, _ = stepper.step(states, frame_at(T0 + 9 * HOUR), isolate=False)
    assert fake.calls["build_boosters"] == 2  # 新的一根 1H
    assert fake.calls[f"step_traps:{venues[0]}"] == 1
    states, out = stepper.step(states, frame_at(T0 + 12 * HOUR), isolate=False)
    assert fake.calls[f"step_traps:{venues[0]}"] == 2  # 新的一根 4H
    assert out.wave is not None
    assert len(out.wave.boosters) == 6


# ---------------------------------------------------------------- Runner
def _walk_all(
    runner: Runner, frames: History, fake: FakeCalcs, rules: StructureRules, log: MemoryEventLog
) -> tuple[P2States, list]:  # type: ignore[type-arg]
    results = list(
        walk(
            runner, frames, init_states(fake.calcs(), rules), step_times(T0, END, STEP), log,
            isolate=False,
        )
    )  # fmt: skip
    return results[-1].states, results


def test_profile_is_only_built_for_rounds_with_candidates_and_feeds_the_context_line(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    frames = history(repo, structure_rules, spike=range(600, 660))
    runner = Runner(fake.calcs(), structure_rules, sentinel_cfg, "BTC")
    log = MemoryEventLog()
    _, results = _walk_all(runner, frames, fake, structure_rules, log)

    with_profile = [r for r in results if r.profiled is not None]
    assert 0 < len(with_profile) < len(results) / 2  # 绝大多数步不算分布
    assert all(r.snapshot.range_block is not None for r in results[20:])
    for result in results:  # 规则看到的箱体永远是没补分布的（线上与回放一致）
        block = result.snapshot.range_block
        assert block is None or (block.range_4h.poc is None and block.range_1h.poc is None)
    in_box = [
        r for r in with_profile
        if r.events and r.profiled is not None and r.profiled.range_4h is not None
        and r.profiled.range_4h.in_range
    ]  # fmt: skip
    assert in_box
    shown = in_box[0].profiled
    assert shown is not None
    assert shown.range_4h is not None
    assert shown.range_4h.poc is not None
    assert in_box[0].events[0].context == f"4H poc={shown.range_4h.poc}"  # 上下文行用补完分布的
    assert {e.rule_id for e in log.events} == {"box_breakout", "pivot_confirmed", "cvd_divergence"}
    keys = [e.dedup_key for e in log.events]
    assert len(keys) == len(set(keys))  # 电平触发的候选被引擎按键去重，每件事只出一次


def test_eager_profile_computes_it_every_round(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    frames = history(repo, structure_rules)
    runner = Runner(fake.calcs(), structure_rules, sentinel_cfg, "BTC")
    states = init_states(fake.calcs(), structure_rules)
    result = runner.run(
        states, frames.frame(T0 + DAY), NO_EXTRAS, None, MemoryEventLog(),
        isolate=True, eager_profile=True,
    )  # fmt: skip
    assert result.profiled is not None
    fake.broken = {"vp_levels"}
    in_box_at = next(
        t for t in step_times(T0 + DAY, END, STEP)
        if (r := runner.run(states, frames.frame(t), NO_EXTRAS, None, MemoryEventLog(),
                            isolate=True, eager_profile=True)).out.range_4h is not None
        and r.out.range_4h.in_range
    )  # fmt: skip
    broken = runner.run(
        states, frames.frame(in_box_at), NO_EXTRAS, None, MemoryEventLog(),
        isolate=True, eager_profile=True,
    )  # fmt: skip
    assert broken.profiled is not None  # 分布算不出：箱体照常给出，只是没有三线
    assert broken.profiled.range_4h is not None
    assert broken.profiled.range_4h.poc is None
    with pytest.raises(RuntimeError, match="vp_levels"):
        runner.run(states, frames.frame(in_box_at), NO_EXTRAS, None, MemoryEventLog(),
                   isolate=False, eager_profile=True)  # fmt: skip


def test_snapshot_keeps_last_good_values_for_a_part_that_failed_this_round(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    frames = history(repo, structure_rules, spike=range(600, 660))
    runner = Runner(fake.calcs(), structure_rules, sentinel_cfg, "BTC")
    log = MemoryEventLog()
    states = init_states(fake.calcs(), structure_rules)
    good = runner.run(states, frames.frame(T0 + DAY), NO_EXTRAS, None, log,
                      isolate=True, eager_profile=False)  # fmt: skip
    assert good.snapshot.divergences
    assert good.snapshot.available == {"structure", "traps", "bars", "spot_flow"}
    assert set(good.snapshot.bars) == {"perp.15m", "perp.1h", "perp.4h", "spot.4h"}
    before = len(log.events)

    fake.broken = {"step_divergence", "advance:4h", "evaluate_rules"}
    bad = runner.run(good.states, frames.frame(T0 + DAY + STEP), NO_EXTRAS, good.snapshot, log,
                     isolate=True, eager_profile=False)  # fmt: skip
    assert set(bad.failed) == {PART_STRUCTURE, PART_DIVERGENCE, "sentinels"}
    assert bad.snapshot.divergences == good.snapshot.divergences  # 沿用，不拿空值顶替
    assert bad.snapshot.range_block == good.snapshot.range_block
    assert "structure" in bad.snapshot.available
    assert bad.events == ()

    fake.broken = set()
    again = runner.run(bad.states, frames.frame(T0 + DAY + 2 * STEP), NO_EXTRAS, bad.snapshot,
                       log, isolate=True, eager_profile=False)  # fmt: skip
    assert again.failed == ()
    assert len(log.events) == before  # 恢复的那一轮没有把一直都在的背离当成新出现的
    assert snapshot_days(sentinel_cfg) == 32.0


# ---------------------------------------------------------------- 事件簿
def test_memory_log_ignores_repeats() -> None:
    log = MemoryEventLog()
    first = event("box_breakout:a", T0)
    assert log.add([first, event("box_breakout:b", T0 + MIN)]) != ()
    assert log.add([first]) == ()
    assert [e.dedup_key for e in log.recent(T0 + MIN, T0 + HOUR)] == ["box_breakout:b"]
    assert [e.dedup_key for e in log.recent(0, T0)] == ["box_breakout:a"]  # 两端都含
    assert list(log.by_key("box_breakout:a", T0)) == [first]
    assert list(log.by_key("box_breakout:a", T0 + 1)) == []
    assert len(log.events) == 2
    log.add([event("box_breakout:c", T0 - MIN)])  # 不按时间顺序记入也查得对
    assert [e.dedup_key for e in log.recent(0, T0)] == ["box_breakout:c", "box_breakout:a"]
    assert [e.dedup_key for e in log.events][-1] == "box_breakout:c"


def test_store_log_counts_an_event_as_new_only_once(repo: MarketRepo) -> None:
    first, second = event("box_breakout:a", T0), event("box_breakout:b", T0 + MIN)
    assert StoreEventLog(repo).add([first, second]) == (first, second)
    again = StoreEventLog(repo)  # 「重启」：新的事件簿、同一个库
    assert again.add([first, second, event("box_breakout:c", T0 + 2 * MIN)]) == (
        event("box_breakout:c", T0 + 2 * MIN),
    )
    assert len(repo.sentinel_events(0, 2**60)) == 3
    assert [e.dedup_key for e in again.recent(T0 + MIN, T0 + HOUR)] == [
        "box_breakout:b", "box_breakout:c",
    ]  # fmt: skip
    assert [e.dedup_key for e in again.recent(0, T0 + MIN)] == ["box_breakout:a", "box_breakout:b"]
    assert repo.backfilled_event_ids([first.id, second.id]) == frozenset()


def test_store_log_keeps_too_old_events_in_memory_and_marks_backfilled_ones(
    repo: MarketRepo,
) -> None:
    log = StoreEventLog(repo, persist_since_ms=T0 + HOUR, backfill_before_ms=T0 + 3 * HOUR)
    ancient, old, live = (
        event("box_breakout:x", T0), event("box_breakout:y", T0 + 2 * HOUR),
        event("box_breakout:z", T0 + 4 * HOUR),
    )  # fmt: skip
    assert log.add([ancient, old, live]) == (ancient, old, live)
    assert log.add([ancient]) == ()
    stored = repo.sentinel_events(0, 2**60)
    assert [e.id for e in stored] == [old.id, live.id]  # 超出保留期的不写库
    assert repo.backfilled_event_ids([e.id for e in stored]) == {old.id}  # 足够新的不标
    assert [e.id for e in log.recent(0, 2**60)] == [old.id, live.id, ancient.id]  # 但都参与去重
    assert [e.id for e in log.by_key("box_breakout:x", 0)] == [ancient.id]


def test_long_dedup_windows_are_looked_up_by_key(repo: MarketRepo, sentinel_cfg: EngineCfg) -> None:
    now_ms = T0 + 10 * DAY
    window_h = sentinel_cfg.engine.recent_window_h
    assert sentinel_cfg.rules["pivot_confirmed"].dedup_s > window_h * 3600
    log = StoreEventLog(repo)
    old_pivot = event("pivot_confirmed:small:1", now_ms - 5 * DAY, "pivot_confirmed")
    old_box = event("box_breakout:4h:1", now_ms - 5 * DAY)
    recent = event("box_breakout:4h:2", now_ms - HOUR)
    log.add([old_pivot, old_box, recent])

    def cand(rule_id: str, key: str) -> Candidate:
        return Candidate(rule_id, 1, "warn", "标题", (), (), key)

    found, later = recent_events(
        log,
        [cand("pivot_confirmed", old_pivot.dedup_key), cand("pivot_confirmed", old_pivot.dedup_key),
         cand("box_breakout", old_box.dedup_key), cand("没有这条规则", "x")],
        now_ms,
        sentinel_cfg,
    )  # fmt: skip
    # 近 48 小时的全部，加上去重窗口（7 天）更长的那条规则按键补查到的；窗口短的不补查
    assert {e.id for e in found} == {recent.id, old_pivot.id}
    assert later == frozenset()


def test_rewalking_history_skips_what_is_already_recorded_later_without_using_up_the_caps(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    """重建 / 补算走到某一步时，库里可能已有时刻更晚的事件（以前线上或上一次重建留下的）。"""
    now_ms = T0 + DAY
    log = StoreEventLog(repo)
    known = event("box_breakout:4h:1", now_ms + 2 * HOUR)  # 同一件事，之后已经记过
    crowd = [event(f"cvd_divergence:{i}", now_ms + i * MIN, "cvd_divergence") for i in range(1, 80)]
    earlier = event("box_breakout:4h:0", now_ms - HOUR)
    log.add([known, *crowd, earlier])

    def cand(key: str) -> Candidate:
        return Candidate("box_breakout", 1, "warn", "标题", (), (), key, 97_000.0)

    candidates = [cand(known.dedup_key), cand("box_breakout:4h:2")]
    found, later = recent_events(log, candidates, now_ms, sentinel_cfg)
    assert [e.id for e in found] == [earlier.id]  # 之后的那些不交给引擎：不占这一轮的每小时限额
    assert later == {known.dedup_key}

    seen: list[tuple[list[str], list[str]]] = []
    real = fake.run_engine

    def spy(candidates: Any, recent_events: Any, now_ms: int, cfg: Any, **kw: Any) -> Any:
        seen.append(([c.dedup_key for c in candidates], [e.dedup_key for e in recent_events]))
        return real(candidates, recent_events, now_ms, cfg, **kw)

    calcs = replace(fake.calcs(), run_engine=spy)
    snapshot = Runner(calcs, structure_rules, sentinel_cfg, "BTC").run(
        init_states(calcs, structure_rules),
        Frame(now_ms, 97_000.0, lambda *a: (), lambda start: (), lambda venue: (), None, ()),
        NO_EXTRAS, None, MemoryEventLog(), isolate=False, eager_profile=False,
    ).snapshot  # fmt: skip
    fresh = sentinel_round(calcs, sentinel_cfg, log, candidates, snapshot, None)
    assert [e.dedup_key for e in fresh] == ["box_breakout:4h:2"]  # 记过的那件事不再产生一遍
    assert seen == [(["box_breakout:4h:2"], [earlier.dedup_key])]
    assert sentinel_round(calcs, sentinel_cfg, log, [cand(known.dedup_key)], snapshot, None) == ()
    assert len(seen) == 1  # 候选全都记过：连引擎都不用叫


def test_boosters_are_rebuilt_when_a_lagging_input_series_catches_up(
    repo: MarketRepo, structure_rules: StructureRules, fake: FakeCalcs
) -> None:
    """评审 L-09：整点那一轮现货的最后一根 1H 还没到，下一轮到了——缓存键必须跟着变。"""
    frames = history(repo, structure_rules)
    stepper = Stepper(fake.calcs(), structure_rules)
    states = init_states(fake.calcs(), structure_rules)
    spot = (structure_rules.primary.venue, "spot")

    def lagging(t_ms: int) -> Frame:
        frame = frames.frame(t_ms)

        def bars(venue: Any, market: Any, timeframe: Any) -> Any:
            found = frame.bars(venue, market, timeframe)
            return found[:-1] if (venue, market) == spot and timeframe == "1h" else found

        return replace(frame, bars=bars)

    at = T0 + 9 * HOUR
    states, _ = stepper.step(states, lagging(at), isolate=False)  # 现货少最后一根 1H
    assert fake.calls["build_boosters"] == 1
    states, _ = stepper.step(states, lagging(at + MIN), isolate=False)  # 仍然没到：沿用
    assert fake.calls["build_boosters"] == 1
    states, _ = stepper.step(states, frames.frame(at + 2 * MIN), isolate=False)  # 现货条到了
    assert fake.calls["build_boosters"] == 2
    states, _ = stepper.step(states, frames.frame(at + 3 * MIN), isolate=False)
    assert fake.calls["build_boosters"] == 2


# ---------------------------------------------------------------- 助推因子的取数窗口
BOOSTER_NOW = T0 + 40 * DAY  # 整点
_FLOW_IDS = ("F_zperp_24h", "F_zperp_7d", "F_spot_perp24", "V_mkt24h", "O_dvol_pct")


def _hourly(venue: Any, market: Any, end_ms: int) -> tuple[BarAgg, ...]:
    """截至 `end_ms` 的 40 天 1H 条；净买量与成交量每小时都不同（确定性），少一小时就看得出来。"""
    out = []
    for open_ms in range(end_ms - 40 * DAY, end_ms, HOUR):
        k = open_ms // HOUR + len(venue) * 7 + len(market)
        vol = 100.0 + k * 37 % 91
        net = float(k * 53 % 101 - 50)
        out.append(BarAgg(venue, market, "BTC", "1h", open_ms, 100.0, 101.0, 99.0, 100.0,
                          vol, (vol + net) / 2, (vol - net) / 2, 60))  # fmt: skip
    return tuple(out)


def _booster_values(
    fake: FakeCalcs, rules: StructureRules, now_ms: int, last_close_ms: int
) -> dict[str, float | None]:
    """用真实的助推因子计算器走一步；各序列最后一根 1H 条收在 `last_close_ms`。"""
    dvol = tuple(DvolPoint("BTC", BOOSTER_NOW - d * DAY, 40.0 + d % 7) for d in range(365, 0, -1))
    frame = Frame(
        now_ms=now_ms,
        price=100.0,
        bars=lambda venue, market, tf: _hourly(venue, market, last_close_ms) if tf == "1h" else (),
        profile_bars=lambda start: (),
        oi=lambda venue: (),
        dvol=DvolPoint("BTC", BOOSTER_NOW, 43.0),
        dvol_history=dvol,
    )
    calcs = replace(fake.calcs(), build_boosters=build_boosters)
    _, out = Stepper(calcs, rules).step(init_states(calcs, rules), frame, isolate=False)
    assert out.wave is not None
    return {b.id: b.value for b in out.wave.boosters if b.id in _FLOW_IDS}


@pytest.mark.parametrize("late_ms", [1, MIN, 3 * MIN, HOUR - 1])
def test_boosters_do_not_depend_on_how_late_after_the_hour_the_round_runs(
    structure_rules: StructureRules, fake: FakeCalcs, late_ms: int
) -> None:
    """P5 规格 2.2：窗口按整点截。整点与整点后几分钟的输出逐值相同（以前少算最早一小时）。"""
    on_time = _booster_values(fake, structure_rules, BOOSTER_NOW, BOOSTER_NOW)
    late = _booster_values(fake, structure_rules, BOOSTER_NOW + late_ms, BOOSTER_NOW)
    assert set(on_time) == set(_FLOW_IDS)
    assert None not in on_time.values()
    assert late == on_time


def test_booster_window_stays_full_when_the_last_bar_lags_by_one_hour(
    structure_rules: StructureRules, fake: FakeCalcs
) -> None:
    """刚过整点、上一小时还没聚合出来：窗口右端退到上一根，左端也要跟着多留一小时。"""
    last_close = BOOSTER_NOW - HOUR
    lagging = _booster_values(fake, structure_rules, BOOSTER_NOW + MIN, last_close)
    primary = structure_rules.primary.venue
    everything = BoosterInputs(
        perp_bars=_hourly(primary, "perp", last_close),
        spot_bars=_hourly(primary, "spot", last_close),
        volume_bars={
            venue: _hourly(venue, "perp", last_close)
            for venue in structure_rules.wave.boosters.volume_venues
        },
        dvol=None,
        dvol_history=(),
    )
    full = {b.id: b.value for b in build_boosters(everything, BOOSTER_NOW + MIN, structure_rules)}
    for booster_id in ("F_zperp_24h", "F_zperp_7d", "F_spot_perp24", "V_mkt24h"):
        assert full[booster_id] is not None
        assert lagging[booster_id] == full[booster_id]
