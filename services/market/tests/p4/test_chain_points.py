"""只读链上库：可得时刻、版本分段、各种读不到都只让链上因子没有数，线上分数一格不受影响。"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path

import pytest

from market.config import Settings
from market.p4 import chain_points
from market.p4.api import P4Deps
from market.p4.chain_points import (
    AVAIL_LAG_MS,
    CHAIN_SERIES,
    COLUMNS,
    ChainPoints,
    open_chain_points,
)
from market.p4.panel_job import PanelJob, load_factors, stored_row
from market.p4.reader import MarketReader
from market.p4.scorer_job import build_job
from market.p4.storage import P4Store
from market.storage.repo import MarketRepo
from quant.asof import AsOf
from quant.factors.panel import build_row
from quant.factors.spec import FactorValue
from quant.series import Point

from . import test_panel_job as panel
from .chain_rig import HL, LAGGING, LOTS, add_rows, hourly, write_chain_db
from .helpers import DAY, HOUR, MIN, SYMBOL, T0
from .scorer_rig import logged

LOGGER = "market.p4.chain_points"
FACTORS = load_factors(None)
CHAIN_FACTORS = {
    "P_hl_magnet", "P_hl_trap_skew", "P_hl_smart_chg", "P_hl_whale_chg", "P_cex_lots_skew",
    "P_hl_coverage",
}  # fmt: skip
EIGHT = T0 + 8 * HOUR
NOW = EIGHT + 2 * MIN
MAGNET = "hl.magnet_bias"
LONG = "cex.lots_long_btc:okx"


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "chain.db"


def load(path: Path, now_ms: int = NOW) -> dict[str, tuple[Point, ...]]:
    return dict(ChainPoints(path).load(SYMBOL, now_ms))


# ---------------------------------------------------------------- 读数
def test_a_reading_becomes_available_one_hour_after_its_hour(path: Path) -> None:
    """写入方只写当前整点的行：到下一个整点，上一个整点的行一定已经写下了。"""
    write_chain_db(path, [(MAGNET, EIGHT - HOUR, 0.3, HL), (MAGNET, EIGHT, 0.9, HL)])
    assert load(path)[MAGNET] == (
        Point(EIGHT - HOUR, EIGHT, 0.3, None), Point(EIGHT, EIGHT + AVAIL_LAG_MS, 0.9, None),
    )  # fmt: skip


def test_the_series_are_the_ones_the_factors_ask_for(
    repo: MarketRepo, store: P4Store, path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: set[str] = set()
    original = MarketReader.points

    def noted(self: MarketReader, metric: str, start_ms: int, end_ms: int) -> tuple[Point, ...]:
        asked.add(metric)
        return original(self, metric, start_ms, end_ms)

    monkeypatch.setattr(MarketReader, "points", noted)
    write_chain_db(path)
    _compute(repo, store, path)
    assert {name for name in asked if name.startswith(("hl.", "cex."))} == set(CHAIN_SERIES)


def test_nulls_other_symbols_and_distant_rows_are_left_out(path: Path) -> None:
    write_chain_db(path, [
        (MAGNET, NOW - 46 * DAY, 0.1, HL), (MAGNET, EIGHT - 2 * HOUR, 0.2, HL),
        (MAGNET, EIGHT - HOUR, None, HL),
    ])  # fmt: skip
    add_rows(path, [(MAGNET, EIGHT, 0.8, HL)], symbol="ETH")
    assert [p.value for p in load(path)[MAGNET]] == [0.2]


def test_only_the_newest_rule_version_is_used(path: Path) -> None:
    """口径变了：新旧两段不能相减，也不能一起当历史。"""
    write_chain_db(path, [
        (MAGNET, EIGHT - 3 * HOUR, 0.1, HL), (MAGNET, EIGHT - 2 * HOUR, 0.2, "hl-rules-v2"),
        (MAGNET, EIGHT - HOUR, None, "hl-rules-v2"),
    ])  # fmt: skip
    assert [p.value for p in load(path)[MAGNET]] == [0.2]


def test_lagging_lot_readings_are_never_used(path: Path) -> None:
    rows = [(LONG, EIGHT - 2 * HOUR, 5.0, LAGGING), (LONG, EIGHT - HOUR, 6.0, LAGGING)]
    write_chain_db(path, rows)
    assert load(path)[LONG] == ()
    add_rows(path, [(LONG, EIGHT, 7.0, LOTS)])
    assert [p.value for p in load(path)[LONG]] == [7.0]


def test_the_query_uses_the_primary_key(path: Path) -> None:
    write_chain_db(path)
    with closing(sqlite3.connect(path)) as conn:
        plan = conn.execute(
            f"EXPLAIN QUERY PLAN {chain_points._SQL}", (MAGNET, SYMBOL, 0, 1)
        ).fetchall()
    (step,) = [row[-1] for row in plan]  # 只有一步：不扫全表，也不另外排序
    assert "SEARCH chain_metric_points USING PRIMARY KEY (metric=? AND symbol=? AND ts_ms>?" in step


def test_the_connection_cannot_write(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """两道保险各自都管用：连接本身只读打开，`query_only` 也开着。"""
    write_chain_db(path, [(MAGNET, EIGHT, 0.5, HL)])
    delete = "DELETE FROM chain_metric_points"
    seen: list[object] = []

    def meddling(conn: sqlite3.Connection, *_: object) -> tuple[Point, ...]:
        seen.append(conn.execute("PRAGMA query_only").fetchone()[0])
        for guard in ("ON", "OFF"):
            conn.execute(f"PRAGMA query_only = {guard}")
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                conn.execute(delete)
        return ()

    monkeypatch.setattr(ChainPoints, "_series", staticmethod(meddling))
    load(path)
    assert seen == [1, *([0] * (len(CHAIN_SERIES) - 1))]
    monkeypatch.undo()
    assert [p.value for p in load(path)[MAGNET]] == [0.5]


def test_not_configured_means_no_reader() -> None:
    assert open_chain_points(None) is None
    assert isinstance(open_chain_points("sqlite:///data/chain.db"), ChainPoints)


# ---------------------------------------------------------------- 读不到
def _missing(path: Path) -> None:
    """文件不存在：服务没装，或路径写错了。"""


def _no_table(path: Path) -> None:
    write_chain_db(path, create="CREATE TABLE other (x INTEGER)")


def _fewer_columns(path: Path) -> None:
    write_chain_db(path, create="CREATE TABLE chain_metric_points (metric TEXT, symbol TEXT, "
                                "ts_ms BIGINT, value FLOAT)")  # fmt: skip


def _not_a_database(path: Path) -> None:
    path.write_bytes(b"not a database" * 200)


def _odd_values(path: Path) -> None:
    write_chain_db(path)
    add_rows(path, [(MAGNET, EIGHT, "abc", HL)])  # type: ignore[list-item]


@pytest.mark.parametrize(
    ("make", "reason"),
    [
        (_missing, "文件不存在"),
        (_no_table, "缺少约定的列"),
        (_fewer_columns, "rule_version"),
        (_not_a_database, "SQLITE_NOTADB"),
        (_odd_values, "ValueError"),
    ],
)
def test_anything_unreadable_is_an_empty_result(
    path: Path, make: Callable[[Path], None], reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    make(path)
    points = ChainPoints(path)
    with caplog.at_level("INFO", logger=LOGGER):
        assert points.load(SYMBOL, NOW) == {}
        assert points.load(SYMBOL, NOW + MIN) == {}
    bad = [r for r in caplog.records if r.getMessage() == "chain_points_unavailable"]
    assert len(bad) == 1  # 一直坏着只说一次
    assert reason in logged(caplog, "chain_points_unavailable")["reason"]
    assert str(path) not in caplog.text


def test_extra_columns_do_not_matter(path: Path) -> None:
    """链上服务升了结构、多了列：照读。"""
    columns = ", ".join(f"{name} BLOB" for name in COLUMNS)
    write_chain_db(path, create=f"CREATE TABLE chain_metric_points ({columns}, note TEXT)")
    add_rows(path, [(MAGNET, EIGHT, 0.5, HL)])
    assert [p.value for p in load(path)[MAGNET]] == [0.5]


@pytest.fixture
def locked(path: Path) -> Iterator[Path]:
    """别的进程独占着整个库（升级结构时就是这样）。"""
    write_chain_db(path, hourly([EIGHT - HOUR]), wal=False)
    with closing(sqlite3.connect(path, isolation_level=None)) as holder:
        holder.execute("BEGIN EXCLUSIVE")
        yield path


def test_a_locked_database_is_given_up_quickly(
    locked: Path, caplog: pytest.LogCaptureFixture
) -> None:
    started = time.monotonic()
    with caplog.at_level("WARNING", logger=LOGGER):
        assert ChainPoints(locked, busy_s=0.05).load(SYMBOL, NOW) == {}
    assert time.monotonic() - started < 1.0
    assert "SQLITE_BUSY" in logged(caplog, "chain_points_unavailable")["reason"]


def test_a_read_that_takes_too_long_is_cut_off(
    path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write_chain_db(path, hourly([EIGHT - i * HOUR for i in range(1, 24 * 40)]))
    ticks = iter([0.0, *([9.0] * 1_000)])
    slow = ChainPoints(path, budget_s=1.0, monotonic=lambda: next(ticks))
    with caplog.at_level("WARNING", logger=LOGGER):
        assert slow.load(SYMBOL, NOW) == {}
    assert logged(caplog, "chain_points_unavailable")["reason"] == "SQLITE_INTERRUPT"


def test_it_recovers_by_itself_and_says_so_once(
    path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    points = ChainPoints(path)
    assert points.load(SYMBOL, NOW) == {}
    write_chain_db(path, hourly([EIGHT - HOUR]))
    with caplog.at_level("INFO", logger=LOGGER):
        assert points.load(SYMBOL, NOW)[MAGNET]
        points.load(SYMBOL, NOW)
    said = [r for r in caplog.records if r.getMessage() == "chain_points_available"]
    assert len(said) == 1
    fields = logged(caplog, "chain_points_available")
    assert (fields["was"], fields["newest_ms"]) == ("文件不存在", EIGHT - HOUR)
    assert (fields["points"], fields["empty"]) == (len(CHAIN_SERIES), [])


def test_no_connection_is_left_behind(path: Path) -> None:
    """读完就放手：链上服务要独占整个库才能升级结构。"""
    write_chain_db(path, hourly([EIGHT - HOUR]))
    assert load(path)[MAGNET]
    with closing(sqlite3.connect(path, timeout=0, isolation_level=None)) as writer:
        writer.execute("PRAGMA locking_mode = EXCLUSIVE")
        writer.execute("BEGIN EXCLUSIVE")
        writer.execute("DELETE FROM chain_metric_points")
        writer.execute("COMMIT")


# ---------------------------------------------------------------- 接上面板与评分
def _reader(repo: MarketRepo, store: P4Store, now_ms: int, path: Path | None) -> MarketReader:
    chain = None if path is None else ChainPoints(path, busy_s=0.05)
    return MarketReader(repo, store, SYMBOL, now_ms, panel.PARAMS, chain)


def _compute(
    repo: MarketRepo, store: P4Store, path: Path | None, grid_ms: int = EIGHT
) -> dict[str, FactorValue]:
    """面板任务算一格，返回库里的取值。"""
    panel.fed(store, grid_ms)
    now_ms = grid_ms + panel.SETTLE
    deps = P4Deps(store, _reader(repo, store, now_ms, path), None, None, repo)  # type: ignore[arg-type]
    PanelJob(FACTORS, panel.TIMING).run(panel.cycle(now_ms), deps)
    return {value.factor_id: value for value in store.factor_row(grid_ms)}


def test_the_library_is_read_once_per_cycle(
    repo: MarketRepo, store: P4Store, path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_chain_db(path, hourly([EIGHT - HOUR]))
    calls: list[int] = []
    original = ChainPoints.load

    def counted(self: ChainPoints, symbol: str, now_ms: int) -> object:
        calls.append(now_ms)
        return original(self, symbol, now_ms)

    monkeypatch.setattr(ChainPoints, "load", counted)
    _compute(repo, store, path)
    assert len(calls) == 1


def test_six_factors_get_their_readings(repo: MarketRepo, store: P4Store, path: Path) -> None:
    write_chain_db(path, hourly([EIGHT - i * HOUR for i in range(30, 0, -1)]))
    got = _compute(repo, store, path)
    skew = got["P_cex_lots_skew"]
    assert (skew.raw, skew.as_of_ms) == (0.5, EIGHT)
    assert got["P_hl_trap_skew"].raw == pytest.approx(0.5, abs=1e-6)
    assert got["P_hl_smart_chg"].raw == pytest.approx(0.24)  # 每小时 +0.01，24 小时
    assert got["P_hl_magnet"].raw is not None
    assert got["P_hl_coverage"].raw is not None


@pytest.mark.parametrize(("age_h", "reason"), [(1, None), (2, None), (3, "stale_input")])
def test_readings_older_than_120_minutes_are_stale(
    repo: MarketRepo, store: P4Store, path: Path, age_h: int, reason: str | None
) -> None:
    """120 分钟前的那一行刚好还能用，再旧一格就是过期，不拿旧数冒充。"""
    write_chain_db(path, hourly([EIGHT - age_h * HOUR]))
    got = _compute(repo, store, path)["P_hl_coverage"]
    assert (got.raw is None, got.reason if got.raw is None else None) == (
        reason is not None, reason,
    )  # fmt: skip


def test_the_reading_of_this_very_hour_is_not_used(
    repo: MarketRepo, store: P4Store, path: Path
) -> None:
    """整点刚过它可能已经写下、也可能还没有：用了的话，事后重算的结果会不一样。"""
    write_chain_db(path, hourly([EIGHT]))
    assert _compute(repo, store, path)["P_hl_coverage"].raw is None


def _stale(path: Path) -> None:
    write_chain_db(path, hourly([EIGHT - 5 * HOUR]))


def _good(path: Path) -> None:
    write_chain_db(path, hourly([EIGHT - HOUR]))


@pytest.mark.parametrize(
    ("make", "reasons"),
    [
        (_missing, {"not_connected"}),
        (_no_table, {"not_connected"}),
        (_stale, {"stale_input"}),
        (_good, None),
    ],
)
def test_the_live_score_does_not_depend_on_the_chain_database(
    clean_env: pytest.MonkeyPatch, repo: MarketRepo, store: P4Store, path: Path,
    make: Callable[[Path], None], reasons: set[str] | None,
) -> None:  # fmt: skip
    """缺失、过旧、读得到：共有因子逐值相同，线上照样出块、分数一样。"""
    make(path)
    _check_live_score(clean_env, repo, store, path, reasons)


def test_the_live_score_does_not_wait_for_a_locked_chain_database(
    clean_env: pytest.MonkeyPatch, repo: MarketRepo, store: P4Store, locked: Path
) -> None:
    _check_live_score(clean_env, repo, store, locked, {"not_connected"})


def _check_live_score(
    env: pytest.MonkeyPatch, repo: MarketRepo, store: P4Store, path: Path, reasons: set[str] | None
) -> None:
    env.setenv("RELAY_INGEST_SECRET", "unit-test-secret")
    env.setenv("RELAY_INGEST_URL", "http://relay.test")
    panel.seed(repo, store, EIGHT, start_ms=panel.TWO_WEEKS, series=panel.ALL)
    got = _compute(repo, store, path)
    if reasons is not None:
        assert {got[name].reason for name in CHAIN_FACTORS} == reasons
    reader = _reader(repo, store, EIGHT + panel.SETTLE, None)
    without = build_row(AsOf(reader, EIGHT, strict=True), EIGHT, panel.OLD, store)
    assert {v.factor_id: v for v in without.values} == {k: got[k] for k in panel.OLD.ids}
    assert stored_row(store, FACTORS, EIGHT) is not None
    settings = Settings()
    deps = P4Deps(store, reader, None, settings, repo)
    result = build_job(settings, store).run(panel.cycle(EIGHT + panel.SETTLE), deps)
    assert "score" in result.extra
    (row,) = store.scores(0, 2**60)
    assert (row.scorer_version, row.ts_ms) == ("scorer_v0_1", EIGHT)
