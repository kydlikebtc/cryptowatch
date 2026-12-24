"""停机补算交来的整点格：信箱收什么、线上那一侧什么时候写、什么时候不写。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from contract import samples
from market.domain import DvolPoint, MarketKind, OiSnap, Venue
from market.domain_p2 import BarAgg, Timeframe
from market.p4.api import CycleCtx
from market.p4.storage import P4Store
from market.p4.structure_feed import CURSOR_KEY, StructureFeed, StructureTiming
from market.p4.structure_fill import GridBox
from market.rules.structure_model import StructureRules
from market.runtime.p2.frames import Frame
from market.runtime.p2.step import StepOutput
from market.storage import StorageError
from market.storage.repo import MarketRepo
from quant.factors.spec import FactorValue
from quant.series import Point, is_official

from .helpers import HOUR, MIN, SYMBOL, T0, bars
from .scorer_rig import logged
from .structure_rig import SERIES, p2_points, reader

SETTLE, WINDOW = 2 * MIN, 5 * MIN
STALE = 15 * MIN
DVOL = "p2.booster.O_dvol_pct"
IN_RANGE = "p2.range4h.in_range"
H = T0 + 5 * HOUR
RANGE = samples.build_range_block()
type Lag = tuple[tuple[str, str], ...]


def frame(now_ms: int, *, lag: Lag = (), dvol_age_ms: int | None = 0) -> Frame:
    """整点上的一帧；`lag` 里的序列还停在上一根 1h 条。"""

    def bars_of(venue: Venue, market: MarketKind, timeframe: Timeframe) -> tuple[BarAgg, ...]:
        close_ms = now_ms - (HOUR if (venue, market) in lag else 0)
        bar = BarAgg(venue, market, SYMBOL, timeframe, close_ms - HOUR, 1.0, 1.0, 1.0, 1.0, 1.0)
        return (bar,)

    dvol = None if dvol_age_ms is None else DvolPoint(SYMBOL, now_ms - dvol_age_ms, 50.0)
    return Frame(
        now_ms, 97_000.0, bars_of, lambda start_ms: (),
        lambda venue: (OiSnap(venue, SYMBOL, now_ms, 1_000.0, 1.0),), dvol, (),
    )  # fmt: skip


def step(now_ms: int, **changes: object) -> StepOutput:
    out = StepOutput(now_ms, 1.0, RANGE.range_4h, RANGE.range_1h, RANGE.wave, (),
                     samples.build_pivots_block(), (), ())  # fmt: skip
    return replace(out, **changes)  # type: ignore[arg-type]


@pytest.fixture
def box(structure_rules: StructureRules) -> GridBox:
    return GridBox(structure_rules)


@pytest.fixture
def feed(
    repo: MarketRepo, store: P4Store, structure_rules: StructureRules, box: GridBox
) -> StructureFeed:
    for venue, market in SERIES:
        repo.upsert_bars_1m(bars(T0, (H - T0) // MIN, venue=venue, market=market))
    return StructureFeed(repo, store, structure_rules, StructureTiming(SETTLE, WINDOW), box)


def take(box: GridBox, *hours: int, **kwargs: object) -> None:
    for hour in hours:
        box.take(frame(hour, **kwargs), step(hour), dvol_stale_ms=STALE)  # type: ignore[arg-type]


def cycle(
    feed: StructureFeed, repo: MarketRepo, store: P4Store, now_ms: int, *, ready: bool = True,
    catching_up: bool = False,
) -> int:  # fmt: skip
    ctx = CycleCtx(now_ms, {}, step(now_ms) if ready else None, catching_up=catching_up)
    return feed.run(ctx, reader(repo, store, now_ms))


def grids(store: P4Store, metric: str = IN_RANGE) -> list[int]:
    return [point.ts_ms for point in store.points(metric, 0, 2**60)]


def panel_at(store: P4Store, ts_ms: int) -> None:
    official = is_official(ts_ms)
    value = FactorValue("F_x", 1, ts_ms, official, 1.0, None, 0.1, 1.0, 1, 0.0, None, ts_ms)
    store.upsert_factor_values([value], "live")


# ---------------------------------------------------------------- 信箱
def test_a_cell_is_stamped_with_its_own_hour(box: GridBox) -> None:
    take(box, H - HOUR, H)
    first, second = box.cells()
    assert (first.grid_ms, second.grid_ms) == (H - HOUR, H)
    assert first.complete
    for points in first.points.values():
        assert [(p.ts_ms, p.avail_ms) for p in points] == [(H - HOUR, H - HOUR)]
    assert {IN_RANGE, DVOL, "p2.booster.F_zperp_24h", "p2.trap.net_share"} <= set(first.points)


def test_an_hour_without_its_primary_bars_is_not_a_cell(box: GridBox) -> None:
    take(box, H, lag=(("binance", "perp"),))
    assert box.cells() == ()


def test_a_lagging_side_series_only_costs_its_own_boosters(box: GridBox) -> None:
    take(box, H, lag=(("okx", "perp"),))
    (cell,) = box.cells()
    assert not cell.complete
    assert "p2.booster.V_mkt24h" not in cell.points
    assert "p2.booster.F_zperp_24h" in cell.points


def test_a_step_with_a_failed_part_is_not_complete(box: GridBox) -> None:
    """那一步有一块没算出来：还在写入窗口里就让线上那一轮重算，别抢先写。"""
    box.take(frame(H), step(H, failed=("pivots",)), dvol_stale_ms=STALE)
    (cell,) = box.cells()
    assert not cell.complete


@pytest.mark.parametrize(("age_ms", "kept"), [(STALE, True), (STALE + 1, False), (None, False)])
def test_dvol_older_than_live_would_accept_is_left_out(
    box: GridBox, age_ms: int | None, kept: bool
) -> None:
    """补算的 DVOL 容差有一天多，线上只有十几分钟：停机期间没采到，就不能拿停机前的充数。"""
    take(box, H, dvol_age_ms=age_ms)
    (cell,) = box.cells()
    assert (DVOL in cell.points, cell.complete) == (kept, kept)


# ---------------------------------------------------------------- 写
def test_missed_hours_are_written_before_the_current_one(
    feed: StructureFeed, box: GridBox, repo: MarketRepo, store: P4Store,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    store.kv_set(CURSOR_KEY, str(H - 3 * HOUR), H)
    take(box, H - 2 * HOUR, H - HOUR)
    with caplog.at_level("INFO"):
        assert cycle(feed, repo, store, H + 65_000) > 0
    assert grids(store) == [H - 2 * HOUR, H - HOUR, H]
    assert store.kv_get(CURSOR_KEY) == str(H)
    assert box.cells() == ()
    assert "structure_feed_filled" in caplog.text
    assert "structure_feed_gap" not in caplog.text  # 补齐了就不该再报缺口


def test_a_hole_that_stays_is_still_reported(
    feed: StructureFeed, box: GridBox, repo: MarketRepo, store: P4Store,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    store.kv_set(CURSOR_KEY, str(H - 4 * HOUR), H)
    take(box, H - 3 * HOUR, H - HOUR)  # 中间那个整点主序列没有 K 线
    cycle(feed, repo, store, H + 65_000)
    assert logged(caplog, "structure_feed_gap")["missed"] == 1


def test_cells_already_written_are_left_alone(
    feed: StructureFeed, box: GridBox, repo: MarketRepo, store: P4Store
) -> None:
    """那一格当时只写了一项（别的序列没齐）：不改它的值，也不往里补别的序列。"""
    kept = Point(H - HOUR, H - HOUR, 0.0, None)
    store.insert_points({IN_RANGE: (kept,)})
    take(box, H - 2 * HOUR, H - HOUR)
    cycle(feed, repo, store, H + MIN, ready=False)
    points = p2_points(store)
    assert kept in points[IN_RANGE]
    assert grids(store) == [H - 2 * HOUR, H - HOUR]
    for name in set(points) - {IN_RANGE}:
        assert [p.ts_ms for p in points[name]] == [H - 2 * HOUR], name


def test_an_hour_whose_own_panel_is_stored_is_left_alone(
    feed: StructureFeed, box: GridBox, repo: MarketRepo, store: P4Store,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """只看那一格自己的面板：更早、面板从没落库的整点照样补（因子只按整点取 `p2.*`）。"""
    panel_at(store, H - HOUR)
    take(box, H - 2 * HOUR, H - HOUR, H)
    with caplog.at_level("INFO"):
        cycle(feed, repo, store, H + 10 * MIN, ready=False)
    assert grids(store) == [H - 2 * HOUR, H]
    assert box.cells() == ()
    assert logged(caplog, "structure_feed_filled")["panel_stored"] == [H - HOUR]


def test_the_feed_waits_for_a_restore_instead_of_giving_up(
    feed: StructureFeed, box: GridBox, repo: MarketRepo, store: P4Store
) -> None:
    """恢复拖过了写入窗口：先等着；补算把这一格交来就写，面板随后才轮到。"""
    late = H + SETTLE + WINDOW
    assert cycle(feed, repo, store, late, ready=False) == 0
    assert store.kv_get(CURSOR_KEY) is None
    take(box, H)
    assert cycle(feed, repo, store, late + MIN) > 0
    assert (grids(store), store.kv_get(CURSOR_KEY)) == ([H], str(H))


def test_a_partial_current_cell_waits_for_the_live_round(
    feed: StructureFeed, box: GridBox, repo: MarketRepo, store: P4Store
) -> None:
    """当前整点还在写入窗口里：补算时某一所还没到齐，线上这一轮能写得更全，让它写。"""
    take(box, H, lag=(("okx", "perp"),))
    assert cycle(feed, repo, store, H + SETTLE, ready=False) == 0
    assert len(box.cells()) == 1  # P2 还没就绪：留着，不丢
    assert cycle(feed, repo, store, H + SETTLE + MIN) > 0
    assert grids(store, "p2.booster.V_mkt24h") == [H]
    cycle(feed, repo, store, H + SETTLE + 2 * MIN)
    assert box.cells() == ()


def test_a_current_cell_without_dvol_waits_for_the_live_round(
    feed: StructureFeed, box: GridBox, repo: MarketRepo, store: P4Store
) -> None:
    """刚重启时库里没有新鲜的 DVOL，采集器跑过一轮就有了：抢先写会让这一格永久少一项。"""
    take(box, H, dvol_age_ms=None)
    assert cycle(feed, repo, store, H + MIN, ready=False) == 0
    assert cycle(feed, repo, store, H + 2 * MIN) > 0
    assert grids(store, DVOL) == [H]


def test_past_hours_without_dvol_are_still_written(
    feed: StructureFeed, box: GridBox, repo: MarketRepo, store: P4Store
) -> None:
    """停机期间没有采 DVOL 是常态：过去的整点等不来更全的，其余各项照写。"""
    take(box, H - 2 * HOUR, H - HOUR, dvol_age_ms=None)
    cycle(feed, repo, store, H + MIN, ready=False)
    assert (grids(store), grids(store, DVOL)) == ([H - 2 * HOUR, H - HOUR], [])


def test_a_partial_current_cell_is_used_once_the_window_closes(
    feed: StructureFeed, box: GridBox, repo: MarketRepo, store: P4Store
) -> None:
    take(box, H, lag=(("okx", "perp"),))
    assert cycle(feed, repo, store, H + SETTLE + WINDOW) > 0
    assert grids(store) == [H]
    assert grids(store, "p2.booster.V_mkt24h") == []


def test_cells_survive_a_failed_write(
    feed: StructureFeed, box: GridBox, repo: MarketRepo, store: P4Store,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    take(box, H - HOUR)

    def locked(*_: object) -> int:
        raise StorageError("库被锁住了")

    with monkeypatch.context() as patch:
        patch.setattr(P4Store, "insert_points", locked)
        with pytest.raises(StorageError):
            cycle(feed, repo, store, H + 1_000)
    assert len(box.cells()) == 1
    cycle(feed, repo, store, H + 2_000)
    assert grids(store)[0] == H - HOUR


def test_an_hour_missed_by_a_gap_waits_for_the_catch_up(
    feed: StructureFeed, repo: MarketRepo, store: P4Store, box: GridBox
) -> None:
    """线上那一轮是一步跨过来的：不拿它充整点的读数，过了写入窗口也不放弃，等补算交来那一格。"""
    late = H + SETTLE + WINDOW + MIN
    for now_ms in (H + MIN, late):
        assert cycle(feed, repo, store, now_ms, catching_up=True) == 0
        assert store.kv_get(CURSOR_KEY) is None
    take(box, H)
    assert cycle(feed, repo, store, late + MIN, catching_up=True) > 0
    assert (grids(store), store.kv_get(CURSOR_KEY)) == ([H], str(H))
