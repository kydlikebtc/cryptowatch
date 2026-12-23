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
from market.p4.panel_job import PanelJob, PanelTiming, build_job, stored_row
from market.p4.reader import MarketReader, ReaderParams
from market.p4.storage import P4Store, open_p4_store
from market.p4.structure_feed import CURSOR_KEY
from market.runtime.p2.step import StepOutput
from market.storage.repo import MarketRepo, open_repo
from quant.asof import AsOf
from quant.factors.panel import build_row
from quant.factors.spec import FactorSet, FactorValue, load_factor_set
from quant.rules import RulesError

from .helpers import DAY, HOUR, MIN, SYMBOL, T0, bar, point
from .scorer_rig import logged

SETTLE = 2 * MIN
TIMING = PanelTiming(settle_ms=SETTLE, deadline_ms=58 * MIN)
PARAMS = ReaderParams(own_min_coverage=0.9, basis_step_ms=5 * MIN, stable_delay_ms=6 * HOUR)
FACTORS = load_factor_set()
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
    assert not job.due(NINE + SETTLE - 1)
    assert job.due(NINE + SETTLE)
    fed(store, NINE)
    run(job, repo, store, NINE + SETTLE)
    assert not job.due(NINE + 59 * MIN)
    assert not job.due(NINE + HOUR + SETTLE - 1)
    assert job.due(NINE + HOUR + SETTLE)


@pytest.mark.parametrize(("ready", "cursor"), [(False, NINE), (True, NINE - HOUR), (True, None)])
def test_waits_until_the_inputs_of_this_hour_are_in(
    repo: MarketRepo, store: P4Store, ready: bool, cursor: int | None
) -> None:
    """P2 还在回补 / 重建，或结构序列还没写到这一格：算出来就是错的正式值，先等。"""
    job = PanelJob(FACTORS, TIMING)
    if cursor is not None:
        fed(store, cursor)
    run(job, repo, store, NINE + SETTLE, ready=ready)
    assert store.latest_factor_ts() is None
    assert job.due(NINE + SETTLE + MIN)  # 下一轮再看
    fed(store, NINE)
    run(job, repo, store, NINE + SETTLE + MIN)
    assert store.latest_factor_ts() == NINE


def test_does_not_wait_past_the_hour(
    repo: MarketRepo, store: P4Store, caplog: pytest.LogCaptureFixture
) -> None:
    job = PanelJob(FACTORS, TIMING)
    run(job, repo, store, NINE + TIMING.deadline_ms - 1, ready=False)
    assert store.latest_factor_ts() is None
    with caplog.at_level("WARNING", logger="market.p4.panel_job"):
        run(job, repo, store, NINE + TIMING.deadline_ms, ready=False)
    assert store.latest_factor_ts() == NINE
    fields = logged(caplog, "panel_inputs_not_ready")
    assert (fields["p2_ready"], fields["structure_cursor"]) == (False, None)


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
def test_build_job_reads_the_settings(settings: Settings, store: P4Store) -> None:
    changed = settings.model_copy(update={"p4_panel_settle_s": 300})
    job = build_job(changed, store)
    assert not job.due(NINE + 5 * MIN - 1)
    assert job.due(NINE + 5 * MIN)


def test_the_deadline_never_comes_before_the_settle_delay(
    settings: Settings, repo: MarketRepo, store: P4Store
) -> None:
    changed = settings.model_copy(update={"p4_panel_settle_s": 3_599, "interval_s": 1_800})
    job = build_job(changed, store)
    assert not job.due(NINE + 3_598_000)
    assert job.due(NINE + 3_599_000)


def test_a_missing_rules_file_is_an_error(
    settings: Settings, store: P4Store, tmp_path: Path
) -> None:
    with pytest.raises(RulesError):
        build_job(settings.model_copy(update={"p4_rules_dir": tmp_path}), store)
