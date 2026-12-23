"""结构序列的线上写入：什么时候写、等、放弃；真实计算器连续两小时每个整点恰好一格。"""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import replace
from functools import partial

import pytest
from sqlalchemy import Connection

from contract import samples
from market.domain import Bar1m, MarketKind, OiSnap, Venue
from market.p4.api import CycleCtx
from market.p4.reader import MarketReader, ReaderParams
from market.p4.storage import P4Store, open_p4_store
from market.p4.structure_feed import CURSOR_KEY, StructureFeed, StructureTiming
from market.rules.structure_model import StructureRules
from market.runtime.p2.calcs import default_calcs
from market.runtime.p2.history import HistoryParams, load_history
from market.runtime.p2.states import P2States, init_states
from market.runtime.p2.step import StepOutput, Stepper
from market.storage.repo import MarketRepo, open_repo
from quant.factors.spec import FactorValue
from quant.series import Point

from .helpers import DAY, HOUR, MIN, SYMBOL, T0, bars

SETTLE, WINDOW = 2 * MIN, 5 * MIN
PARAMS = ReaderParams(0.9, 5 * MIN, 6 * HOUR)
SERIES: tuple[tuple[Venue, MarketKind], ...] = (
    ("binance", "perp"), ("binance", "spot"), ("bybit", "perp"), ("okx", "perp"),
)  # fmt: skip
H = T0 + 2 * HOUR
RANGE = samples.build_range_block()


@pytest.fixture
def feed(repo: MarketRepo, store: P4Store, structure_rules: StructureRules) -> StructureFeed:
    return StructureFeed(repo, store, structure_rules, StructureTiming(SETTLE, WINDOW))


def seed(repo: MarketRepo, until_ms: int, *, skip: tuple[tuple[str, str], ...] = ()) -> None:
    for venue, market in SERIES:
        if (venue, market) not in skip:
            minutes = (until_ms - T0) // MIN
            repo.upsert_bars_1m(bars(T0, minutes, venue=venue, market=market))


def step(now_ms: int, **changes: object) -> StepOutput:
    out = StepOutput(now_ms, 1.0, RANGE.range_4h, RANGE.range_1h, RANGE.wave, (),
                     samples.build_pivots_block(), (), ())  # fmt: skip
    return replace(out, **changes)  # type: ignore[arg-type]


def run(
    feed: StructureFeed, repo: MarketRepo, store: P4Store, now_ms: int,
    out: StepOutput | None = None, *, no_step: bool = False,
) -> int:  # fmt: skip
    reader = MarketReader(repo, store, SYMBOL, now_ms, PARAMS)
    current = None if no_step else out or step(now_ms)
    return feed.run(CycleCtx(now_ms, {}, current), reader)


def grids(store: P4Store, metric: str = "p2.range4h.in_range") -> list[int]:
    return [point.ts_ms for point in store.points(metric, 0, 2**60)]


# ---------------------------------------------------------------- 时机
def test_writes_as_soon_as_the_last_hour_is_in_and_only_once(
    feed: StructureFeed, repo: MarketRepo, store: P4Store
) -> None:
    seed(repo, H - MIN)
    assert run(feed, repo, store, H + 5_000) == 0  # 08:59 那根还没到
    seed(repo, H)
    assert run(feed, repo, store, H + 65_000) > 0
    assert run(feed, repo, store, H + 125_000) == 0
    assert grids(store) == [H]
    assert store.kv_get(CURSOR_KEY) == str(H)
    (point,) = store.points("p2.range4h.pos_pct", 0, 2**60)
    box = RANGE.range_4h
    assert box.low is not None
    assert box.width_usd is not None
    close_at_h = 100_000.0 + (H - T0) // MIN - 1  # 不是步进时的现价
    assert point.value == pytest.approx((close_at_h - box.low) / box.width_usd * 100)


def test_a_lagging_side_series_only_costs_its_own_boosters(
    feed: StructureFeed, repo: MarketRepo, store: P4Store
) -> None:
    seed(repo, H, skip=(("okx", "perp"),))
    assert run(feed, repo, store, H + MIN) == 0  # 再等等
    assert run(feed, repo, store, H + SETTLE) > 0  # 面板这一轮就要算：不能再等
    assert grids(store) == [H]
    assert grids(store, "p2.booster.V_mkt24h") == []
    assert grids(store, "p2.booster.F_zperp_24h") == [H]


def test_a_failed_part_is_retried_until_the_panel_is_due(
    feed: StructureFeed, repo: MarketRepo, store: P4Store
) -> None:
    seed(repo, H)
    broken = step(H + MIN, divergences=None, failed=("divergence",))
    assert run(feed, repo, store, H + MIN, broken) == 0
    late = replace(broken, now_ms=H + SETTLE)
    assert run(feed, repo, store, H + SETTLE, late) > 0
    assert grids(store, "p2.div.active_dir") == []


@pytest.mark.parametrize("missing", ["step", "bars"])
def test_gives_up_when_the_window_closes(
    feed: StructureFeed, repo: MarketRepo, store: P4Store, missing: str
) -> None:
    seed(repo, H if missing == "step" else H - MIN)
    no_step = missing == "step"
    assert run(feed, repo, store, H + SETTLE + WINDOW - 1, no_step=no_step) == 0
    assert store.kv_get(CURSOR_KEY) is None  # 还在等
    assert run(feed, repo, store, H + SETTLE + WINDOW, no_step=no_step) == 0
    assert store.kv_get(CURSOR_KEY) == str(H)
    seed(repo, H)
    assert run(feed, repo, store, H + 10 * MIN) == 0  # 晚到的数据也不补写
    assert grids(store) == []


def test_never_writes_behind_a_stored_panel(
    feed: StructureFeed, repo: MarketRepo, store: P4Store
) -> None:
    seed(repo, H)
    value = FactorValue("F_x", 1, H, False, 1.0, None, 0.1, 1.0, 1, 0.0, None, H)
    store.upsert_factor_values([value], "live")
    assert run(feed, repo, store, H + SETTLE) == 0
    assert grids(store) == []


def test_restart_does_not_repeat_or_backfill(
    feed: StructureFeed, repo: MarketRepo, store: P4Store, structure_rules: StructureRules,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    seed(repo, H + 3 * HOUR)
    assert run(feed, repo, store, H + MIN) > 0
    reborn = StructureFeed(repo, store, structure_rules, StructureTiming(SETTLE, WINDOW))
    assert run(reborn, repo, store, H + 2 * MIN) == 0
    assert run(reborn, repo, store, H + 3 * HOUR + MIN) > 0
    assert grids(store) == [H, H + 3 * HOUR]  # 停机那两格留空
    assert "structure_feed_gap" in caplog.text


# ---------------------------------------------------------------- 真实计算器
DAYS = 6
END = T0 + DAYS * DAY


def _wave_bars(venue: Venue, market: MarketKind) -> list[Bar1m]:
    def price(i: int) -> float:
        return 97_000 + 900 * math.sin(i / 700) + 320 * math.sin(i / 95) + 60 * math.sin(i / 23)

    out = []
    for i in range(DAYS * 1440 + 5):
        opened, closed = price(i), price(i + 1)
        vol, share = 20 + 6 * math.sin(i / 310), 0.6 if closed >= opened else 0.4
        out.append(
            Bar1m(venue, market, SYMBOL, T0 + i * MIN, opened, max(opened, closed) + 4,
                  min(opened, closed) - 4, closed, vol, vol * share, vol * (1 - share))
        )  # fmt: skip
    return out


class Rig:
    """真实步进器：状态从零推到某一刻，之后可以从同一份状态试走不同的下一步。"""

    def __init__(self, repo: MarketRepo, rules: StructureRules) -> None:
        self.repo, self.rules = repo, rules
        calcs = default_calcs()
        params = HistoryParams(END + 5 * MIN, 10 * MIN, HOUR)
        self.history = load_history(repo, rules, SYMBOL, params)
        self.stepper = Stepper(calcs, rules)
        self.zero = init_states(calcs, rules)

    def go(self, states: P2States, now_ms: int) -> tuple[P2States, StepOutput]:
        return self.stepper.step(states, self.history.frame(now_ms), isolate=False)


@pytest.fixture(scope="module")
def rig(structure_rules: StructureRules) -> Iterator[Rig]:
    repo = open_repo("sqlite://")
    for venue, market in SERIES:
        repo.upsert_bars_1m(_wave_bars(venue, market))
    snaps = [
        OiSnap(venue, SYMBOL, T0 + i * 5 * MIN, 50_000 + i, 1.0)
        for venue in ("binance", "bybit", "okx") for i in range(DAYS * 288 + 1)
    ]  # fmt: skip
    repo.insert_oi(snaps)
    yield Rig(repo, structure_rules)
    repo.close()


def _snapshot(store: P4Store) -> dict[str, tuple[Point, ...]]:
    from quant.factors.metrics import METRICS

    names = [spec.name for spec in METRICS if spec.name.startswith("p2.")]
    return {name: found for name in names if (found := store.points(name, 0, 2**60))}


def _live(rig: Rig, start_ms: int, stop_ms: int, *, down: range = range(0)) -> dict[str, object]:
    """从 `start_ms` 起每分钟一轮；`down` 里的时刻进程不在。返回写下的全部序列。"""
    store = open_p4_store(rig.repo, SYMBOL, start_ms)
    clear = ("DELETE FROM p4_metric_points", "DELETE FROM p4_kv WHERE key != 'schema_version'")
    for sql in clear:
        rig.repo._db.write("test", partial(Connection.exec_driver_sql, statement=sql))
    feed = StructureFeed(rig.repo, store, rig.rules, StructureTiming(SETTLE, WINDOW))
    states, _ = rig.go(rig.zero, start_ms)
    for now_ms in range(start_ms, stop_ms, MIN):
        if now_ms in down:
            continue
        states, out = rig.go(states, now_ms + 20_000)
        run(feed, rig.repo, store, now_ms + 20_000, out)
    return dict(_snapshot(store))


def test_two_hours_live_write_exactly_one_row_per_hour(rig: Rig) -> None:
    start = END - 2 * HOUR - 5 * MIN
    written = _live(rig, start, END + 3 * MIN)
    hours = [END - 2 * HOUR, END - HOUR, END]
    for name in ("p2.range4h.in_range", "p2.wave.phase", "p2.div.active_dir", "p2.trap.net_share"):
        assert [p.ts_ms for p in written[name]] == hours, name  # type: ignore[attr-defined]


def test_a_missed_hour_stays_a_hole(rig: Rig) -> None:
    start = END - 2 * HOUR - 5 * MIN
    down = range(END - HOUR - MIN, END - HOUR + 8 * MIN)
    written = _live(rig, start, END + 3 * MIN, down=down)
    series = written["p2.range4h.in_range"]
    assert [p.ts_ms for p in series] == [END - 2 * HOUR, END]  # type: ignore[attr-defined]


def test_a_late_round_gives_the_same_values_as_an_on_time_one(rig: Rig) -> None:
    """整点后第 0 分钟与第 4 分钟写下的一格逐值相同：随时刻变化的量都按整点重算了。"""
    late = range(END, END + 4 * MIN)
    on_time = _live(rig, END - 5 * MIN, END + 5 * MIN)
    delayed = _live(rig, END - 5 * MIN, END + 5 * MIN, down=late)
    assert on_time == delayed
    assert "p2.range4h.edge_dist_atr" in on_time or "p2.breakout4h.state" in on_time
