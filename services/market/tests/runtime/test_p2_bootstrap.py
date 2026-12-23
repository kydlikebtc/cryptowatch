"""启动时的状态准备：从零重建、重启补算；重建期事件只落库不外推，重启不重发。"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from contract import SentinelEvent
from market.rules.structure_model import StructureRules
from market.runtime.p2.bootstrap import Bootstrap, Restored, history_params
from market.runtime.p2.runner import Runner, step_times
from market.runtime.p2.states import load_meta, load_states, save_meta, save_states
from market.runtime.tuning import Tuning
from market.sentinel.types import EngineCfg
from market.storage.repo import MarketRepo, open_repo

from .p2_fakes import DAY, HOUR, MIN, T0, FakeCalcs, seed_bars

MINUTES = 2 * 1440
END = T0 + MINUTES * MIN
MID = T0 + 30 * HOUR
STEP = 15 * MIN
SPIKES = (*range(600, 660), *range(2760, 2820))  # 第二段落在 MID 之后、END 前两小时内
TUNING = Tuning(p2_catchup_gap_min=120)
EVERYTHING = (0, 2**60)


@pytest.fixture
def other() -> Iterator[MarketRepo]:
    store = open_repo("sqlite://")
    yield store
    store.close()


def bootstrap(
    repo: MarketRepo, rules: StructureRules, cfg: EngineCfg, fake: FakeCalcs,
    tuning: Tuning = TUNING,
) -> Bootstrap:  # fmt: skip
    return Bootstrap(Runner(fake.calcs(), rules, cfg, "BTC"), repo, tuning)


def keep(repo: MarketRepo, rules: StructureRules, restored: Restored) -> None:
    """线上那一轮会做的事：把准备好的状态与来历写进库。"""
    save_states(repo, restored.states, None, rules.rule_version, restored.meta.stepped_ms)
    save_meta(repo, restored.meta, rules.rule_version, restored.meta.stepped_ms)


def ids(events: tuple[SentinelEvent, ...]) -> list[str]:
    return [e.id for e in events]


def test_fresh_rebuild_stores_every_event_as_backfilled_and_hands_none_back(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    seed_bars(repo, MINUTES, spike_at=SPIKES)
    restored = bootstrap(repo, structure_rules, sentinel_cfg, fake).restore(END)

    assert restored is not None
    assert restored.mode == "fresh"
    assert restored.events == ()  # 重建期间的事件一条也不外推
    assert restored.steps == len(step_times(T0, END, STEP))
    assert (restored.meta.history_from_ms, restored.meta.stepped_ms) == (T0, END)
    assert restored.prev is not None
    assert restored.prev.ts_ms == END
    assert restored.states.cursor_ms == END - 4 * HOUR

    stored = repo.sentinel_events(*EVERYTHING)
    assert {e.rule_id for e in stored} == {"box_breakout", "pivot_confirmed", "cvd_divergence"}
    assert repo.backfilled_event_ids(ids(stored)) == frozenset(ids(stored))
    assert all(T0 <= e.ts_ms <= END and e.ts_ms % STEP == 0 for e in stored)
    assert load_states(repo, structure_rules) is None  # 状态由线上那一轮写，这里不写


def test_catching_up_from_saved_states_matches_a_rebuild_from_scratch(
    repo: MarketRepo, other: MarketRepo, structure_rules: StructureRules,
    sentinel_cfg: EngineCfg, fake: FakeCalcs,
) -> None:  # fmt: skip
    for store in (repo, other):
        seed_bars(store, MINUTES, spike_at=SPIKES)
    whole = bootstrap(repo, structure_rules, sentinel_cfg, fake).restore(END)

    boot = bootstrap(other, structure_rules, sentinel_cfg, FakeCalcs(structure_rules))
    first = boot.restore(MID)
    assert first is not None
    keep(other, structure_rules, first)
    resumed = boot.restore(END)

    assert whole is not None
    assert resumed is not None
    assert resumed.mode == "catchup"
    assert resumed.steps == len(step_times(MID, END, STEP))  # 只走停机的那一段
    assert resumed.states == whole.states  # 断点续算与一口气算到底结果相同
    assert resumed.meta == whole.meta
    assert ids(other.sentinel_events(*EVERYTHING)) == ids(repo.sentinel_events(*EVERYTHING))


def test_catch_up_hands_back_only_recent_events_and_a_restart_resends_nothing(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    seed_bars(repo, MINUTES, spike_at=SPIKES)
    boot = bootstrap(repo, structure_rules, sentinel_cfg, fake)
    first = boot.restore(MID)
    assert first is not None
    keep(repo, structure_rules, first)
    resumed = boot.restore(END)
    assert resumed is not None

    stored = repo.sentinel_events(*EVERYTHING)
    late = [e for e in stored if e.ts_ms > MID]
    fresh_since = END - TUNING.p2_catchup_gap_min * MIN
    assert {e.ts_ms >= fresh_since for e in late} == {True, False}  # 两种都有，下面才有意义
    assert ids(resumed.events) == [e.id for e in late if e.ts_ms >= fresh_since]  # 够新的照常外推
    assert "cvd_divergence" in {e.rule_id for e in resumed.events}
    marked = repo.backfilled_event_ids(ids(stored))
    assert marked == {e.id for e in stored if e.ts_ms < fresh_since}  # 其余只落库

    keep(repo, structure_rules, resumed)
    again = boot.restore(END)  # 进程又重启了一次、时间没走
    assert again is not None
    assert (again.mode, again.events) == ("catchup", ())  # 不重发
    assert again.states == resumed.states
    assert ids(repo.sentinel_events(*EVERYTHING)) == ids(stored)  # 库里也没有多出重复的事件
    assert repo.backfilled_event_ids(ids(stored)) == marked


def test_events_older_than_retention_are_not_written(
    repo: MarketRepo, other: MarketRepo, structure_rules: StructureRules,
    sentinel_cfg: EngineCfg, fake: FakeCalcs,
) -> None:  # fmt: skip
    for store in (repo, other):
        seed_bars(store, MINUTES, spike_at=SPIKES)
    bootstrap(repo, structure_rules, sentinel_cfg, fake).restore(END)
    limits = sentinel_cfg.engine.model_copy(update={"retention_days": 1.0})
    short = sentinel_cfg.model_copy(update={"engine": limits})
    restored = bootstrap(other, structure_rules, short, FakeCalcs(structure_rules)).restore(END)

    assert restored is not None
    full = repo.sentinel_events(*EVERYTHING)
    assert ids(other.sentinel_events(*EVERYTHING)) == [e.id for e in full if e.ts_ms >= END - DAY]
    assert min(e.ts_ms for e in full) < END - DAY  # 更早的事件确实产生过，只是没写库


def test_a_stop_request_abandons_the_rebuild(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    seed_bars(repo, MINUTES)
    asked: list[int] = []

    def should_stop() -> bool:
        asked.append(1)
        return len(asked) > 10

    assert bootstrap(repo, structure_rules, sentinel_cfg, fake).restore(
        END, should_stop=should_stop
    ) is None  # fmt: skip
    assert len(asked) == 11


def test_no_history_means_nothing_to_restore(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    assert bootstrap(repo, structure_rules, sentinel_cfg, fake).restore(END) is None
    params = history_params(END, TUNING)
    assert (params.end_ms, params.price_fresh_ms, params.dvol_stale_ms) == (
        END + 1, 5 * MIN, 26 * HOUR,
    )  # fmt: skip


def test_unusable_saved_states_fall_back_to_a_rebuild_from_scratch(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    seed_bars(repo, MINUTES)
    boot = bootstrap(repo, structure_rules, sentinel_cfg, fake)
    first = boot.restore(MID)
    assert first is not None
    save_states(repo, first.states, None, structure_rules.rule_version, MID)  # 有状态、没有来历
    assert load_meta(repo, structure_rules.rule_version) is None

    again = boot.restore(END)
    assert again is not None
    assert again.mode == "fresh"

    keep(repo, structure_rules, again)
    forced = boot.restore(END, fresh=True)  # 历史被往前回补之后：无视库里的状态
    assert forced is not None
    assert forced.mode == "fresh"
    assert forced.states == again.states


# ---------------------------------------------------------------- 评审 L-10：基线步不许吞掉 K 线
LATE_MINUTE = 28 * 60 - 1  # [24h, 28h) 这根 4H 的最后一分钟：上次运行时还没到库


def _seed_without(repo: MarketRepo, missing: int) -> None:
    seed_bars(repo, missing)
    seed_bars(repo, MINUTES - missing - 1, start=missing + 1)


def test_bar_that_arrived_after_the_last_run_still_gets_its_events(
    repo: MarketRepo, other: MarketRepo, structure_rules: StructureRules,
    sentinel_cfg: EngineCfg, fake: FakeCalcs,
) -> None:  # fmt: skip
    """上次线上那一轮没取到最后一根 1m 条就被重启：这根 4H 要在补算里照常跑哨兵，

    不能在「重建上一轮快照」的基线步里被悄悄处理掉（那一步不跑哨兵，事件就永久丢了）。
    """
    stop = T0 + 28 * HOUR
    # 对照：数据一直完整
    seed_bars(repo, MINUTES)
    control = bootstrap(repo, structure_rules, sentinel_cfg, fake)
    first = control.restore(stop)
    assert first is not None
    keep(repo, structure_rules, first)
    assert control.restore(END) is not None
    wanted = repo.sentinel_events(*EVERYTHING)
    on_that_bar = [e for e in wanted if e.ts_ms == stop]
    assert on_that_bar, "造数里这根 4H 收盘时应当有事件，否则这条用例什么都没测"

    # 实验：停机那一刻还缺最后一分钟，4H 条没收盘、状态游标停在上一根
    _seed_without(other, LATE_MINUTE)
    boot = bootstrap(other, structure_rules, sentinel_cfg, FakeCalcs(structure_rules))
    lagging = boot.restore(stop)
    assert lagging is not None
    assert lagging.states.cursor_ms == stop - 8 * HOUR
    keep(other, structure_rules, lagging)
    seed_bars(other, 1, start=LATE_MINUTE)  # 重启后采集补上了这一分钟
    resumed = boot.restore(END)
    assert resumed is not None
    assert resumed.mode == "catchup"

    got = other.sentinel_events(*EVERYTHING)
    assert {e.dedup_key for e in got} == {e.dedup_key for e in wanted}
    late = [e for e in got if e.dedup_key in {x.dedup_key for x in on_that_bar}]
    assert late
    assert all(e.ts_ms > stop for e in late)  # 在补算的第一步报出，而不是凭空消失
    assert resumed.states == control.restore(END).states  # type: ignore[union-attr]


# ---------------------------------------------------------------- 评审 L-06：来历里的点数
def test_meta_counts_the_bars_the_states_were_built_from(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    seed_bars(repo, MINUTES)
    restored = bootstrap(repo, structure_rules, sentinel_cfg, fake).restore(END)
    assert restored is not None
    assert (restored.meta.audit_to_ms, restored.meta.audit_bars) == (END - MIN, MINUTES)


def test_catch_up_keeps_counting_from_where_the_saved_states_left_off(
    repo: MarketRepo, structure_rules: StructureRules, sentinel_cfg: EngineCfg, fake: FakeCalcs
) -> None:
    """重启补算：点数接着上次的往后加，不把停机期间补进「游标之前」的条算进去——

    这样线上那一侧一查就知道游标之前多出了条，会安排从零重建。
    """
    seed_bars(repo, 600)
    seed_bars(repo, MINUTES - 900, start=900)  # 缺 [600, 900)
    boot = bootstrap(repo, structure_rules, sentinel_cfg, fake)
    first = boot.restore(MID)
    assert first is not None
    seen = (MID - T0) // MIN - 300
    assert (first.meta.audit_to_ms, first.meta.audit_bars) == (MID - MIN, seen)
    keep(repo, structure_rules, first)
    assert load_meta(repo, structure_rules.rule_version) == first.meta

    seed_bars(repo, 300, start=600)  # 停机期间回补把缺口填上了
    resumed = boot.restore(END)
    assert resumed is not None
    assert resumed.mode == "catchup"
    assert resumed.meta.history_from_ms == T0
    assert (resumed.meta.audit_to_ms, resumed.meta.audit_bars) == (
        END - MIN,
        seen + (END - MID) // MIN,
    )
    counted = resumed.meta.audit_bars or 0
    assert repo.count_bars_1m("binance", "perp", "BTC", T0, END) == counted + 300
