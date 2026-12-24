"""面板任务：什么时候算、算哪几格、落库幂等，以及线上值 = 事后截断重算。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from market.config import Settings
from market.domain import Bar1m, MarketKind, Venue
from market.p4 import panel_job
from market.p4.api import NOTHING, CycleCtx, P4Deps
from market.p4.owed_slots import owed_slots
from market.p4.panel_job import (
    PANEL_FACTOR_SET,
    PanelJob,
    PanelTiming,
    build_job,
    load_factors,
    row_of,
    stored_row,
)
from market.p4.reader import MarketReader, ReaderParams
from market.p4.storage import P4Store, open_p4_store
from market.p4.structure_feed import CURSOR_KEY
from market.runtime.p2.step import StepOutput
from market.storage.repo import MarketRepo, open_repo
from quant.asof import AsOf
from quant.factors.panel import build_row
from quant.factors.spec import FactorSet, FactorValue, load_factor_set, load_factor_set_version
from quant.rules import RulesError

from .helpers import DAY, HOUR, MIN, SYMBOL, T0, bar, point
from .scorer_rig import logged

SETTLE = 2 * MIN
PATIENCE = 58
TIMING = PanelTiming(settle_ms=SETTLE, deadline_ms=58 * MIN, patience=PATIENCE)
PARAMS = ReaderParams(own_min_coverage=0.9, basis_step_ms=5 * MIN, stable_delay_ms=6 * HOUR)
FACTORS = load_factors(None)
OLD = load_factor_set()
"""换版之前面板算的那一套。"""
START = T0 - 3 * DAY
LONG_AGO = T0 - 32 * DAY
"""够 30 天 z 值窗口的历史。"""
TWO_WEEKS = T0 - 12 * DAY
"""够 7 天窗口与价值区间的历史。"""
NINE = T0 + 9 * HOUR
EIGHT = T0 + 8 * HOUR


type Series = tuple[Venue, MarketKind]
PRIMARY: tuple[Series, ...] = (("binance", "perp"), ("binance", "spot"))
ALL: tuple[Series, ...] = (
    *PRIMARY, ("bybit", "perp"), ("okx", "perp"), ("coinbase", "spot"), ("okx", "spot"),
)  # fmt: skip


@pytest.fixture
def settings(clean_env: pytest.MonkeyPatch) -> Settings:
    clean_env.setenv("RELAY_INGEST_SECRET", "unit-test-secret")
    clean_env.setenv("RELAY_INGEST_URL", "http://relay.test")
    return Settings()


def wavy(
    start_ms: int, end_ms: int, *, scale: float = 1.0, series: Sequence[Series] = PRIMARY
) -> list[Bar1m]:
    """有起伏的确定性行情：价格与买卖量都在变，z 值算得出来。"""
    out: list[Bar1m] = []
    for ts in range(start_ms, end_ms, MIN):
        phase = ts / (47 * MIN)
        close = 100_000 + 900 * math.sin(phase / 9) + 60 * math.sin(phase)
        buy = 1.0 + 0.5 * math.sin(phase / 3)
        out += [bar(ts, close * scale, buy=buy, venue=v, market=m) for v, m in series]
    return out


def seed(
    repo: MarketRepo, store: P4Store, until_ms: int = NINE, *, start_ms: int = START,
    series: Sequence[Series] = PRIMARY,
) -> None:  # fmt: skip
    """K 线加两条点序列，两种取数路径都走到。"""
    repo.upsert_bars_1m(wavy(start_ms, until_ms, series=series))
    hours = range(start_ms, until_ms + 1, HOUR)
    store.insert_points({
        "ls.acct:bybit": [point(ts, 1.0 + 0.1 * math.sin(ts / DAY)) for ts in hours],
        "p2.range4h.in_range": [point(ts, float(ts // HOUR % 2)) for ts in hours],
    })  # fmt: skip


def deps(repo: MarketRepo, store: P4Store, now_ms: int, settings: Settings | None = None) -> P4Deps:
    reader = MarketReader(repo, store, SYMBOL, now_ms, PARAMS)
    return P4Deps(store, reader, None, settings, repo)  # type: ignore[arg-type]


def cycle(now_ms: int, *, ready: bool = True) -> CycleCtx:
    return CycleCtx(now_ms, {}, StepOutput(now_ms, 1.0) if ready else None)


def fed(store: P4Store, grid_ms: int) -> None:
    """结构序列已经处理完这一格。"""
    store.kv_set(CURSOR_KEY, str(grid_ms), grid_ms)


def run(
    job: PanelJob, repo: MarketRepo, store: P4Store, now_ms: int, *, ready: bool = True
) -> None:
    assert job.due(now_ms)
    assert job.run(cycle(now_ms, ready=ready), deps(repo, store, now_ms)) is NOTHING


def look(
    job: PanelJob, repo: MarketRepo, store: P4Store, now_ms: int, *, ready: bool = True
) -> None:
    """主循环的一轮：没到期就什么也不做。"""
    if job.due(now_ms):
        job.run(cycle(now_ms, ready=ready), deps(repo, store, now_ms))


def slots_of(store: P4Store, *slots: int) -> list[bool]:
    return [stored_row(store, FACTORS, slot_ms) is not None for slot_ms in slots]


def readings(values: Sequence[FactorValue]) -> int:
    """真的算出了原始读数的因子数。"""
    return sum(value.raw is not None or value.cat is not None for value in values)


def by_rules(
    values: Sequence[FactorValue], factors: FactorSet = FACTORS
) -> tuple[FactorValue, ...]:
    found = {value.factor_id: value for value in values}
    return tuple(found[spec.id] for spec in factors.factors)


# ---------------------------------------------------------------- 到期
def test_due_once_per_hour_after_the_settle_delay(repo: MarketRepo, store: P4Store) -> None:
    job = PanelJob(FACTORS, TIMING)
    fed(store, NINE)
    look(job, repo, store, NINE + SETTLE - 1)
    assert slots_of(store, EIGHT, NINE) == [True, False]  # 八点的早就能算，九点的还没到时候
    assert not job.due(NINE + SETTLE - 1)
    run(job, repo, store, NINE + SETTLE)
    assert store.latest_factor_ts() == NINE
    assert not job.due(NINE + 59 * MIN)
    assert not job.due(NINE + HOUR + SETTLE - 1)
    assert job.due(NINE + HOUR + SETTLE)


@pytest.mark.parametrize(("ready", "cursor"), [(False, NINE), (True, NINE - HOUR), (True, None)])
def test_waits_until_the_inputs_of_this_hour_are_in(
    repo: MarketRepo, store: P4Store, ready: bool, cursor: int | None
) -> None:
    """P2 还在回补 / 重建，或结构序列还没写到这一格：算出来就是错的值，先等。"""
    job = PanelJob(FACTORS, TIMING)
    if cursor is not None:
        fed(store, cursor)
    run(job, repo, store, NINE + SETTLE, ready=ready)
    assert not store.factor_row(NINE)
    assert job.due(NINE + SETTLE + MIN)  # 下一轮再看
    fed(store, NINE)
    run(job, repo, store, NINE + SETTLE + MIN)
    assert store.latest_factor_ts() == NINE


def test_an_hour_is_not_waited_for_past_its_end(
    repo: MarketRepo, store: P4Store, caplog: pytest.LogCaptureFixture
) -> None:
    job = PanelJob(FACTORS, TIMING)
    fed(store, EIGHT)
    run(job, repo, store, EIGHT + SETTLE)
    run(job, repo, store, NINE + TIMING.deadline_ms - 1, ready=False)
    assert store.latest_factor_ts() == EIGHT
    with caplog.at_level("WARNING", logger="market.p4.panel_job"):
        run(job, repo, store, NINE + TIMING.deadline_ms, ready=False)
    assert store.latest_factor_ts() == NINE
    fields = logged(caplog, "panel_inputs_not_ready")
    assert (fields["p2_ready"], fields["structure_cursor"]) == (False, str(EIGHT))


# ---------------------------------------------------------------- 欠着的正式格
def test_an_official_slot_waits_a_number_of_rounds_not_of_minutes(
    repo: MarketRepo, store: P4Store, caplog: pytest.LogCaptureFixture
) -> None:
    """醒着时一轮一分钟，58 轮就是到这个整点结束前；输入一直不来也不会等更久。"""
    job = PanelJob(FACTORS, TIMING)
    for n in range(PATIENCE - 1):
        look(job, repo, store, EIGHT + MIN // 2 + n * MIN, ready=False)
    assert slots_of(store, EIGHT) == [False]
    with caplog.at_level("WARNING", logger="market.p4.panel_job"):
        look(job, repo, store, EIGHT + MIN // 2 + (PATIENCE - 1) * MIN, ready=False)
    assert slots_of(store, EIGHT) == [True]
    fields = logged(caplog, "panel_inputs_not_ready")
    assert (fields["grid_ms"], fields["rounds"]) == (EIGHT, PATIENCE)


@pytest.mark.parametrize(
    "gaps", [(50, 50, 50, 50, 50), (48, 16, 22, 33, 22, 31, 65), (140, 140), (235, 5)]
)
def test_a_slot_that_has_passed_is_still_computed_once_its_inputs_arrive(
    repo: MarketRepo, store: P4Store, gaps: tuple[int, ...]
) -> None:
    """合着盖子的夜里一轮隔多久没有准：照样等补算，过了这一格也不丢，也不提前抢算。"""
    job, now_ms = PanelJob(FACTORS, TIMING), EIGHT + 10 * MIN
    look(job, repo, store, now_ms, ready=False)
    for gap_min in gaps:
        now_ms += gap_min * MIN
        look(job, repo, store, now_ms, ready=False)
        assert slots_of(store, EIGHT) == [False]
    assert now_ms >= EIGHT + 4 * HOUR
    fed(store, EIGHT)
    look(job, repo, store, now_ms + MIN)
    assert slots_of(store, EIGHT, EIGHT + 4 * HOUR) == [True, False]
    assert owed_slots(store) == (EIGHT + 4 * HOUR,)


def test_owed_slots_are_computed_oldest_first(repo: MarketRepo, store: P4Store) -> None:
    """后一格的标准化基线要用到前一格，所以不许跳着算。"""
    job = PanelJob(FACTORS, TIMING)
    for hours in (0, 4, 8, 9):
        look(job, repo, store, T0 + hours * HOUR + 10 * MIN, ready=False)
    assert owed_slots(store) == (T0, T0 + 4 * HOUR, EIGHT)
    fed(store, T0 + 5 * HOUR)
    look(job, repo, store, NINE + 11 * MIN)
    assert slots_of(store, T0, T0 + 4 * HOUR, EIGHT) == [True, True, False]
    assert owed_slots(store) == (EIGHT,)


def test_one_long_sleep_does_not_rush_the_slot_it_wakes_up_in(
    repo: MarketRepo, store: P4Store
) -> None:
    """睡了九小时、醒来后一直开着：几分钟后补算就到，第一轮不许拿缺数据的凑合。"""
    job = PanelJob(FACTORS, TIMING)
    fed(store, T0)
    look(job, repo, store, T0 + SETTLE)
    woke = T0 + 9 * HOUR + 42 * MIN
    for n in range(4):
        look(job, repo, store, woke + n * MIN, ready=False)
    assert slots_of(store, EIGHT) == [False]
    fed(store, EIGHT)
    look(job, repo, store, woke + 4 * MIN)
    assert slots_of(store, EIGHT, NINE) == [True, False]


def test_the_hourly_preview_waits_for_the_owed_slot(repo: MarketRepo, store: P4Store) -> None:
    """正式格先落库：整点预览的基线要用到它；这一格还欠着时到了时限也不先算预览。"""
    job = PanelJob(FACTORS, TIMING)
    look(job, repo, store, NINE + 57 * MIN, ready=False)
    look(job, repo, store, NINE + 58 * MIN, ready=False)
    assert store.latest_factor_ts() is None
    fed(store, NINE)
    look(job, repo, store, NINE + 59 * MIN)
    assert slots_of(store, EIGHT, NINE) == [True, True]


def test_an_owed_slot_survives_a_restart(repo: MarketRepo, store: P4Store) -> None:
    look(PanelJob(FACTORS, TIMING), repo, store, EIGHT + 3 * HOUR + 50 * MIN, ready=False)
    job = PanelJob(FACTORS, TIMING)
    look(job, repo, store, EIGHT + 4 * HOUR + 10 * MIN, ready=False)
    assert owed_slots(store) == (EIGHT, EIGHT + 4 * HOUR)
    fed(store, EIGHT + 4 * HOUR)
    look(job, repo, store, EIGHT + 4 * HOUR + 11 * MIN)
    assert slots_of(store, EIGHT, EIGHT + 4 * HOUR) == [True, True]
    assert owed_slots(store) == ()


def test_a_slot_that_is_already_stored_is_not_owed_again(repo: MarketRepo, store: P4Store) -> None:
    """重启后 P2 还没就绪：算过的格不再欠着，不耽误预览到时限就算。"""
    fed(store, EIGHT)
    look(PanelJob(FACTORS, TIMING), repo, store, EIGHT + SETTLE)
    look(PanelJob(FACTORS, TIMING), repo, store, NINE + 58 * MIN, ready=False)
    assert owed_slots(store) == ()
    assert slots_of(store, EIGHT, NINE) == [True, True]


def test_a_slot_waits_for_its_inputs_after_more_than_a_day_offline(
    repo: MarketRepo, store: P4Store
) -> None:
    """K 线能回补几十天，断网一天多照样补得齐：醒来第一轮不许拿缺数据的凑合。"""
    job = PanelJob(FACTORS, TIMING)
    look(job, repo, store, T0 + 10 * MIN, ready=False)
    woke = T0 + 30 * HOUR
    look(job, repo, store, woke, ready=False)
    assert slots_of(store, T0) == [False]
    fed(store, T0)
    look(job, repo, store, woke + MIN)
    assert slots_of(store, T0) == [True]


def test_nothing_is_owed_for_longer_than_a_week(repo: MarketRepo, store: P4Store) -> None:
    job = PanelJob(FACTORS, TIMING)
    look(job, repo, store, T0 + 10 * MIN, ready=False)
    look(job, repo, store, T0 + 7 * DAY - MIN, ready=False)
    assert slots_of(store, T0) == [False]
    look(job, repo, store, T0 + 7 * DAY, ready=False)
    assert slots_of(store, T0) == [True]
    assert owed_slots(store) == (T0 + 7 * DAY - 4 * HOUR, T0 + 7 * DAY)


def test_a_clock_that_ran_ahead_for_one_round_blocks_nothing(
    repo: MarketRepo, store: P4Store, caplog: pytest.LogCaptureFixture
) -> None:
    """记下的那一格还没到：现在的整点照算，重启也一样；等它真的到了再按平常的办。"""
    job, ahead = PanelJob(FACTORS, TIMING), EIGHT + 2 * DAY
    fed(store, NINE)
    look(job, repo, store, NINE + SETTLE)
    look(job, repo, store, ahead + 10 * MIN, ready=False)
    assert owed_slots(store) == (ahead,)
    fed(store, NINE + HOUR)
    with caplog.at_level("WARNING", logger="market.p4.panel_job"):
        look(job, repo, store, NINE + HOUR + SETTLE)
    fields = logged(caplog, "panel_slots_ahead_of_clock")
    assert (fields["slot_ms"], fields["ahead"]) == (EIGHT, [ahead])
    assert not job.due(NINE + HOUR + SETTLE + MIN)
    again = PanelJob(FACTORS, TIMING)
    fed(store, NINE + 2 * HOUR)
    look(again, repo, store, NINE + 2 * HOUR + SETTLE)
    assert slots_of(store, NINE + HOUR, NINE + 2 * HOUR, ahead) == [True, True, False]
    assert owed_slots(store) == (ahead,)


def test_a_clock_set_back_for_one_round_forgets_no_debt(repo: MarketRepo, store: P4Store) -> None:
    job = PanelJob(FACTORS, TIMING)
    for hours in (4, 8):
        look(job, repo, store, T0 + hours * HOUR + 10 * MIN, ready=False)
    look(job, repo, store, T0 + 10 * MIN, ready=False)
    assert owed_slots(store) == (T0, T0 + 4 * HOUR, EIGHT)
    fed(store, EIGHT)
    look(job, repo, store, EIGHT + 12 * MIN)
    assert slots_of(store, T0, T0 + 4 * HOUR, EIGHT) == [True, True, True]


def test_a_slot_the_process_never_saw_is_not_owed(repo: MarketRepo, store: P4Store) -> None:
    fed(store, NINE)
    look(PanelJob(FACTORS, TIMING), repo, store, NINE + SETTLE)
    assert slots_of(store, T0 + 4 * HOUR, EIGHT) == [False, True]


# ---------------------------------------------------------------- 算哪几格
def test_first_run_fills_the_current_official_slot_and_this_hour(
    repo: MarketRepo, store: P4Store
) -> None:
    fed(store, NINE)
    run(PanelJob(FACTORS, TIMING), repo, store, NINE + SETTLE)
    official, preview = store.factor_row(EIGHT), store.factor_row(NINE)
    assert len(official) == len(preview) == len(FACTORS.factors)
    assert all(value.official for value in official)
    assert not any(value.official for value in preview)
    assert store.factor_row(NINE - 2 * HOUR) == ()  # 错过的小时预览不补


def test_official_hours_write_one_row(repo: MarketRepo, store: P4Store) -> None:
    fed(store, EIGHT)
    run(PanelJob(FACTORS, TIMING), repo, store, EIGHT + SETTLE)
    assert store.latest_factor_ts() == EIGHT
    assert store.factor_row(EIGHT - 4 * HOUR) == ()


def test_missed_official_slots_stay_missing_and_are_logged(
    repo: MarketRepo, store: P4Store, caplog: pytest.LogCaptureFixture
) -> None:
    fed(store, T0)
    run(PanelJob(FACTORS, TIMING), repo, store, T0 + SETTLE)
    fed(store, T0 + 13 * HOUR)
    with caplog.at_level("WARNING", logger="market.p4.panel_job"):
        run(PanelJob(FACTORS, TIMING), repo, store, T0 + 13 * HOUR + SETTLE)
    assert store.factor_row(T0 + 4 * HOUR) == store.factor_row(EIGHT) == ()
    assert len(store.factor_row(T0 + 12 * HOUR)) == len(FACTORS.factors)
    assert logged(caplog, "panel_slots_missed")["missed"] == 2


# ---------------------------------------------------------------- 幂等
def test_a_restart_in_the_same_hour_keeps_what_was_stored(repo: MarketRepo, store: P4Store) -> None:
    seed(repo, store)
    fed(store, NINE)
    run(PanelJob(FACTORS, TIMING), repo, store, NINE + SETTLE)
    before = store.factor_row(EIGHT), store.factor_row(NINE)
    repo.upsert_bars_1m(wavy(NINE - 2 * HOUR, NINE, scale=1.5))  # 事后修订的 K 线
    run(PanelJob(FACTORS, TIMING), repo, store, NINE + 20 * MIN)
    assert (store.factor_row(EIGHT), store.factor_row(NINE)) == before


def test_an_incomplete_row_is_computed_again(repo: MarketRepo, store: P4Store) -> None:
    """因子集加了新因子、或那一格只有回灌的基线：整行重算。"""
    fed(store, NINE)
    run(PanelJob(FACTORS, TIMING), repo, store, NINE + SETTLE)
    bumped = FACTORS.model_copy(update={"factors": tuple(
        spec.model_copy(update={"version": spec.version + (i == 0)})
        for i, spec in enumerate(FACTORS.factors)
    )})  # fmt: skip
    assert stored_row(store, bumped, NINE) is None
    run(PanelJob(bumped, TIMING), repo, store, NINE + 10 * MIN)
    row = stored_row(store, bumped, NINE)
    assert row is not None
    assert row.values[0].version == FACTORS.factors[0].version + 1


# ---------------------------------------------------------------- 换因子集
def test_switching_the_factor_set_keeps_every_stored_value(
    repo: MarketRepo, store: P4Store, caplog: pytest.LogCaptureFixture
) -> None:
    """同一个整点里换到新因子集：当前这一格只补新因子，已经落库的逐值不变，哪怕输入事后被修订过。"""
    seed(repo, store, start_ms=TWO_WEEKS, series=ALL)
    fed(store, NINE)
    run(PanelJob(OLD, TIMING), repo, store, NINE + SETTLE)
    before = {ts: store.factor_row(ts) for ts in (EIGHT, NINE)}
    assert readings(before[EIGHT]) >= 10
    repo.upsert_bars_1m(wavy(NINE - DAY, NINE, scale=1.5, series=ALL))
    with caplog.at_level("INFO", logger="market.p4.panel_job"):
        run(PanelJob(FACTORS, TIMING), repo, store, NINE + 20 * MIN)
    old_ids, new_ids = set(OLD.ids), set(FACTORS.ids) - set(OLD.ids)
    for ts, was in before.items():
        now = store.factor_row(ts)
        assert tuple(value for value in now if value.factor_id in old_ids) == was
        assert {value.factor_id for value in now} - old_ids == new_ids
        assert stored_row(store, OLD, ts) is not None
        assert stored_row(store, FACTORS, ts) is not None
    fields = logged(caplog, "panel_stored")
    assert (fields["factors"], fields["written"]) == (len(FACTORS.factors), len(new_ids))
    assert store.factor_row(NINE - 5 * HOUR) == ()  # 更早的格不补算


def test_the_panel_set_contains_every_factor_the_packaged_scorers_use() -> None:
    assert load_factors(None).factor_set_version == PANEL_FACTOR_SET
    for version in ("factors-v1", "factors-v2"):
        bound = {(s.id, s.version) for s in load_factor_set_version(version).factors}
        assert bound <= {(s.id, s.version) for s in FACTORS.factors}


def test_a_row_can_be_cut_to_the_factors_that_are_needed(repo: MarketRepo, store: P4Store) -> None:
    fed(store, EIGHT)
    run(PanelJob(OLD, TIMING), repo, store, EIGHT + SETTLE)
    found = store.factor_row(EIGHT)
    assert row_of(SYMBOL, EIGHT, found, FACTORS) is None
    some = OLD.ids[3:1:-1]
    cut = row_of(SYMBOL, EIGHT, found, FACTORS, needed=some)
    assert cut is not None
    assert [value.factor_id for value in cut.values] == list(OLD.ids[2:4])  # 顺序照规则文件
    assert (cut.factor_set_version, cut.official) == (PANEL_FACTOR_SET, True)
    assert row_of(SYMBOL, EIGHT, found, FACTORS, needed=("P_hl_magnet",)) is None


def test_stored_row_has_the_shape_of_a_fresh_one(repo: MarketRepo, store: P4Store) -> None:
    seed(repo, store)
    fed(store, NINE)
    run(PanelJob(FACTORS, TIMING), repo, store, NINE + SETTLE)
    fresh = build_row(AsOf(deps(repo, store, NINE + SETTLE).reader, NINE, strict=True), NINE,
                      FACTORS, store)  # fmt: skip
    assert stored_row(store, FACTORS, NINE) == fresh
    assert stored_row(store, FACTORS, NINE + HOUR) is None


# ---------------------------------------------------------------- 防未来函数
def test_live_values_equal_a_recompute_with_a_poisoned_future(
    repo: MarketRepo, store: P4Store
) -> None:
    """跑到 09:02 时库里已有 09:00 之后的分钟；事后又来了一天离谱的数据：同一格逐值不变。"""
    seed(repo, store, NINE + 2 * MIN, start_ms=LONG_AGO, series=ALL)
    fed(store, NINE)
    run(PanelJob(FACTORS, TIMING), repo, store, NINE + SETTLE)
    live = store.factor_row(EIGHT), store.factor_row(NINE)
    assert readings(live[0]) >= 12  # 相同的不是一整行空值
    repo.upsert_bars_1m(wavy(NINE + 2 * MIN, NINE + DAY, scale=3.0, series=ALL))
    store.insert_points({"ls.acct:bybit": [point(NINE + i * MIN, 99.0) for i in range(1, 60)]})
    late = deps(repo, store, NINE + 2 * DAY).reader
    for grid, stored in zip((EIGHT, NINE), live, strict=True):
        again = build_row(AsOf(late, grid, strict=True), grid, FACTORS, store)
        assert again.values == by_rules(stored)


def test_live_values_equal_a_recompute_on_truncated_history(
    repo: MarketRepo, store: P4Store
) -> None:
    """只喂到 08:00 的库上算 08:00，与 09:02 才算 08:00 的结果相同。"""
    seed(repo, store, start_ms=TWO_WEEKS, series=ALL)
    fed(store, NINE)
    run(PanelJob(FACTORS, TIMING), repo, store, NINE + SETTLE)
    other = open_repo("sqlite://")
    try:
        cut = open_p4_store(other, SYMBOL, T0)
        seed(other, cut, EIGHT, start_ms=TWO_WEEKS, series=ALL)
        fed(cut, EIGHT)
        run(PanelJob(FACTORS, TIMING), other, cut, EIGHT + SETTLE)
        assert cut.factor_row(EIGHT) == store.factor_row(EIGHT)
        assert readings(cut.factor_row(EIGHT)) >= 10
    finally:
        other.close()


# ---------------------------------------------------------------- 出错与日志
def test_a_broken_factor_writes_nothing_and_is_tried_again(
    repo: MarketRepo, store: P4Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = PanelJob(FACTORS, TIMING)
    fed(store, NINE)

    def broken(*_: Any, **__: Any) -> Any:
        raise ZeroDivisionError("因子写错了")

    with monkeypatch.context() as patched:
        patched.setattr(panel_job, "build_row", broken)
        with pytest.raises(ZeroDivisionError):
            job.run(cycle(NINE + SETTLE), deps(repo, store, NINE + SETTLE))
    assert store.latest_factor_ts() is None
    run(job, repo, store, NINE + SETTLE + MIN)
    assert store.latest_factor_ts() == NINE


def test_a_slot_that_always_fails_does_not_block_the_later_ones(
    repo: MarketRepo, store: P4Store, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """那一格的数据有问题、怎么算都报错：等满时限就划掉，后面的照算。"""
    job = PanelJob(FACTORS, TIMING)
    fed(store, NINE)

    def broken(reader: Any, t_ms: int, *rest: Any) -> Any:
        if t_ms == EIGHT:
            raise ZeroDivisionError("这一格的数据坏了")
        return build_row(reader, t_ms, *rest)

    monkeypatch.setattr(panel_job, "build_row", broken)
    for n in range(PATIENCE):
        assert owed_slots(store) == ((EIGHT,) if n else ())
        with pytest.raises(ZeroDivisionError):
            look(job, repo, store, NINE + SETTLE + n * MIN // 4)
    assert owed_slots(store) == ()
    assert logged(caplog, "panel_slot_dropped")["slot_ms"] == EIGHT
    look(job, repo, store, NINE + 30 * MIN)
    assert slots_of(store, EIGHT, NINE) == [False, True]


def test_the_log_says_what_is_missing_and_how_long_it_took(
    repo: MarketRepo, store: P4Store, caplog: pytest.LogCaptureFixture
) -> None:
    ticks = iter([10.0, 10.25])
    job = PanelJob(FACTORS, TIMING, monotonic=lambda: next(ticks))
    fed(store, EIGHT)
    with caplog.at_level("INFO", logger="market.p4.panel_job"):
        run(job, repo, store, EIGHT + SETTLE)
    fields = logged(caplog, "panel_stored")
    assert (fields["ts_ms"], fields["late_ms"], fields["took_ms"]) == (EIGHT, SETTLE, 250)
    assert fields["missing"]["no_data"] > 0
    assert sum(fields["missing"].values()) == fields["factors"] == len(FACTORS.factors)


# ---------------------------------------------------------------- 装配
def test_build_job_reads_the_settings(settings: Settings, repo: MarketRepo, store: P4Store) -> None:
    changed = settings.model_copy(update={"p4_panel_settle_s": 300})
    job = build_job(changed, store)
    fed(store, NINE)
    look(job, repo, store, NINE + 5 * MIN - 1)
    assert slots_of(store, EIGHT, NINE) == [True, False]
    look(job, repo, store, NINE + 5 * MIN)
    assert slots_of(store, EIGHT, NINE) == [True, True]


@pytest.mark.parametrize(("interval_s", "rounds"), [(60, 58), (300, 10), (1_800, 1)])
def test_the_patience_follows_the_main_cycle(
    settings: Settings, repo: MarketRepo, store: P4Store, interval_s: int, rounds: int
) -> None:
    """照主周期醒着跑，正式格最晚在整点结束前算掉。"""
    job = build_job(settings.model_copy(update={"interval_s": interval_s}), store)
    done = []
    for n in range(rounds):
        look(job, repo, store, EIGHT + SETTLE + n * interval_s * 1000, ready=False)
        done += slots_of(store, EIGHT)
    assert done == [False] * (rounds - 1) + [True]


def test_the_deadline_never_comes_before_the_settle_delay(
    settings: Settings, repo: MarketRepo, store: P4Store
) -> None:
    changed = settings.model_copy(update={"p4_panel_settle_s": 3_599, "interval_s": 1_800})
    job = build_job(changed, store)
    look(job, repo, store, EIGHT + 3_598_000, ready=False)
    assert slots_of(store, EIGHT) == [False]
    look(job, repo, store, EIGHT + 3_599_000, ready=False)
    assert slots_of(store, EIGHT) == [True]


def test_a_missing_rules_file_is_an_error(
    settings: Settings, store: P4Store, tmp_path: Path
) -> None:
    with pytest.raises(RulesError):
        build_job(settings.model_copy(update={"p4_rules_dir": tmp_path}), store)
