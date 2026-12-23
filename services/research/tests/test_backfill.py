"""回补流程：续传、幂等、缺口不被掩盖、限流即停整个来源、覆盖情况的日志。"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from common.clock import FixedClock
from quant.series import HOUR_MS, Bar, Point
from research import backfill
from research._backfill_loop import ORIGIN_SUFFIX
from research._status import coverage_pct
from research.backfill import (
    BackfillReport,
    backfill_series,
    build_sources,
    exit_code_of,
    run_backfill,
    run_status,
)
from research.collectors._http import SourceBlockedError
from research.collectors.base import BarSeries, HistorySource, Page, PointSeries, SeriesKey
from research.commands import BackfillArgs, CommandContext, StatusArgs
from research.config import Settings
from research.errors import BackfillError
from research.storage.engine import ResearchStore, open_store
from research.storage.series import Cursor, SeriesCoverage, SeriesRepo

H = HOUR_MS
T = 1_709_251_200_000
OI = PointSeries("oi_base:bybit")
BARS = BarSeries("bybit", "perp", "1h")
NOW = T + 1000 * H


class FakeSource:
    """每小时一行、每页 `rows` 行的来源；`fail_at` 指定第几次请求抛什么。"""

    def __init__(
        self,
        name: str = "fake",
        *,
        rows: int = 3,
        fail_at: dict[int, Exception] | None = None,
        first_ms: int = 0,
        series: tuple[SeriesKey, ...] = (OI,),
    ) -> None:
        self.name = name
        self.starts: list[int] = []
        self.closed = False
        self._rows = rows
        self._fail_at = fail_at or {}
        self._first_ms = first_ms
        self._series = series

    def series(self, symbol: str) -> tuple[SeriesKey, ...]:
        return self._series

    async def fetch(self, symbol: str, series: SeriesKey, start_ms: int, end_ms: int) -> Page:
        self.starts.append(start_ms)
        error = self._fail_at.get(len(self.starts))
        if error is not None:
            raise error
        first = -(-start_ms // H) * H
        stop = min(first + self._rows * H, end_ms)
        times = [ts for ts in range(first, stop, H) if ts >= self._first_ms]
        next_ms = stop if stop < end_ms else None
        if isinstance(series, BarSeries):
            bars = tuple(Bar(t, t + H, 1, 1, 1, 1, 1, None, None, 1.0) for t in times)
            return Page(bars, (), next_ms)
        return Page((), tuple(Point(t, t, 1.0, None) for t in times), next_ms)

    async def aclose(self) -> None:
        self.closed = True


async def _run(
    source: HistorySource, repo: SeriesRepo, from_ms: int, to_ms: int, series: SeriesKey = OI
) -> BackfillReport:
    return await backfill_series(
        source, series, repo, symbol="BTC", from_ms=from_ms, to_ms=to_ms, now_ms=NOW
    )


def _hours(repo: SeriesRepo) -> list[int]:
    return [(p.ts_ms - T) // H for p in repo.read_points(OI.metric, "BTC", 0, NOW)]


# --- 单条序列 ---------------------------------------------------------------


async def test_pages_through_the_range_and_reports_it(store: ResearchStore) -> None:
    source = FakeSource()
    report = await _run(source, store.series, T, T + 7 * H)
    assert report == BackfillReport("fake", OI.key, 7, 3, T, T + 7 * H, None)
    assert source.starts == [T, T + 3 * H, T + 6 * H]
    assert _hours(store.series) == list(range(7))


async def test_bar_series_go_to_the_bar_table(store: ResearchStore) -> None:
    await _run(FakeSource(), store.series, T, T + 4 * H, BARS)
    assert len(store.series.read_bars("bybit", "perp", "BTC", "1h", T, T + 4 * H)) == 4


async def test_never_asks_for_the_future(store: ResearchStore) -> None:
    report = await _run(FakeSource(rows=9999), store.series, NOW - 2 * H, NOW + 99 * H)
    assert (report.rows, report.to_ms) == (2, NOW)


async def test_second_run_only_fetches_what_is_new(store: ResearchStore) -> None:
    await _run(FakeSource(), store.series, T, T + 7 * H)
    again = FakeSource()
    report = await _run(again, store.series, T, T + 9 * H)
    assert again.starts == [T + 6 * H + 1]
    assert (report.rows, _hours(store.series)) == (2, list(range(9)))


async def test_failure_keeps_earlier_pages_and_next_run_resumes(store: ResearchStore) -> None:
    broken = FakeSource(fail_at={3: BackfillError("坏响应")})
    report = await _run(broken, store.series, T, T + 9 * H)
    assert (report.rows, report.pages, report.to_ms) == (6, 2, T + 6 * H)
    assert report.error == "坏响应"
    resumed = FakeSource()
    await _run(resumed, store.series, T, T + 9 * H)
    assert resumed.starts == [T + 6 * H]
    assert _hours(store.series) == list(range(9))


async def test_failure_on_the_first_page_leaves_no_cursor(store: ResearchStore) -> None:
    report = await _run(FakeSource(fail_at={1: BackfillError("x")}), store.series, T, T + H)
    assert (report.rows, report.pages, report.from_ms, report.to_ms) == (0, 0, T, T)
    assert store.series.cursor("fake", OI.key) is None


async def test_rerunning_the_same_page_changes_nothing(store: ResearchStore) -> None:
    await _run(FakeSource(), store.series, T, T + 6 * H)
    before = store.series.read_points(OI.metric, "BTC", 0, NOW)
    store.series.save_cursor(Cursor("fake", OI.key, T + 2 * H, NOW))  # 写完数据、没推进游标就崩了
    await _run(FakeSource(), store.series, T, T + 6 * H)
    assert store.series.read_points(OI.metric, "BTC", 0, NOW) == before


async def test_earlier_start_goes_back_and_fills(store: ResearchStore) -> None:
    await _run(FakeSource(), store.series, T + 6 * H, T + 9 * H)
    earlier = FakeSource()
    await _run(earlier, store.series, T, T + 9 * H)
    assert earlier.starts[0] == T
    assert _hours(store.series) == list(range(9))


async def test_skipped_stretch_is_filled_by_a_later_earlier_start(store: ResearchStore) -> None:
    await _run(FakeSource(), store.series, T, T + 3 * H)
    skipping = FakeSource()
    await _run(skipping, store.series, T + 6 * H, T + 9 * H)
    assert skipping.starts == [T + 6 * H]
    assert _hours(store.series) == [0, 1, 2, 6, 7, 8]
    await _run(FakeSource(), store.series, T, T + 9 * H)
    assert _hours(store.series) == list(range(9)), "跳过的那段不能永远漏掉"


@pytest.mark.parametrize("crash_after", [1, 2])
async def test_interrupted_rewind_never_claims_unfetched_data(
    store: ResearchStore, monkeypatch: pytest.MonkeyPatch, crash_after: int
) -> None:
    await _run(FakeSource(), store.series, T + 12 * H, T + 15 * H)
    real, calls = SeriesRepo.save_cursor, 0

    def flaky(self: SeriesRepo, cursor: Cursor) -> None:
        nonlocal calls
        calls += 1
        if calls > crash_after:
            raise KeyboardInterrupt
        real(self, cursor)

    monkeypatch.setattr(SeriesRepo, "save_cursor", flaky)
    with pytest.raises(KeyboardInterrupt):
        await _run(FakeSource(), store.series, T, T + 15 * H)
    monkeypatch.undo()
    await _run(FakeSource(), store.series, T, T + 15 * H)
    assert _hours(store.series) == list(range(15))


async def test_data_starting_later_than_requested_is_not_refetched(store: ResearchStore) -> None:
    await _run(FakeSource(first_ms=T + 7 * H), store.series, T, T + 9 * H)
    again = FakeSource(first_ms=T + 7 * H)
    await _run(again, store.series, T, T + 10 * H)
    assert again.starts == [T + 8 * H + 1]


async def test_empty_last_page_keeps_the_cursor(store: ResearchStore) -> None:
    await _run(FakeSource(first_ms=NOW), store.series, T, T + 4 * H)
    cursor = store.series.cursor("fake", OI.key)
    assert cursor is not None
    assert cursor.cursor_ms == T + 3 * H - 1, "末页没有数据：下次还要再问一遍"
    origin = store.series.cursor("fake", OI.key + ORIGIN_SUFFIX)
    assert origin is not None
    assert origin.cursor_ms == T


async def test_source_that_does_not_advance_is_an_error(store: ResearchStore) -> None:
    class Stuck(FakeSource):
        async def fetch(self, symbol: str, series: SeriesKey, start_ms: int, end_ms: int) -> Page:
            return Page((), (), start_ms)

    report = await _run(Stuck(), store.series, T, T + 9 * H)
    assert report.error is not None
    assert "没有前进" in report.error


async def test_nothing_to_do_sends_nothing(store: ResearchStore) -> None:
    source = FakeSource()
    report = await _run(source, store.series, T + H, T)
    assert (report.pages, report.from_ms, report.to_ms, report.error) == (0, T + H, T + H, None)
    assert source.starts == []


# --- 命令 -------------------------------------------------------------------


def _context(tmp_path: Path) -> CommandContext:
    settings = Settings.model_validate({"RESEARCH_DB_URL": f"sqlite:///{tmp_path / 'r.db'}"})
    return CommandContext(settings, FixedClock(NOW))


def _use(monkeypatch: pytest.MonkeyPatch, sources: Sequence[FakeSource]) -> None:
    monkeypatch.setattr(backfill, "build_sources", lambda settings: tuple(sources))


def test_blocked_source_stops_but_others_continue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocked = FakeSource("a", fail_at={1: SourceBlockedError("429")}, series=(OI, BARS))
    healthy = FakeSource("b")
    _use(monkeypatch, [blocked, healthy])
    ctx = _context(tmp_path)
    assert run_backfill(ctx, BackfillArgs("all", T, T + 3 * H)) == 1
    assert len(blocked.starts) == 1, "同来源的其余序列不许再试"
    assert healthy.starts == [T]
    assert blocked.closed
    assert healthy.closed


def test_ordinary_failure_does_not_stop_the_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = FakeSource("a", fail_at={1: BackfillError("坏响应")}, series=(OI, BARS))
    _use(monkeypatch, [source])
    assert run_backfill(_context(tmp_path), BackfillArgs("a", T, None)) == 1
    assert len(source.starts) > 1


def test_single_source_and_unknown_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = FakeSource("a"), FakeSource("b")
    _use(monkeypatch, [first, second])
    ctx = _context(tmp_path)
    assert run_backfill(ctx, BackfillArgs("b", T, T + 3 * H)) == 0
    assert first.starts == []
    with pytest.raises(BackfillError, match="a、b、all"):
        run_backfill(ctx, BackfillArgs("nope", T, None))


def test_exit_code() -> None:
    good = BackfillReport("a", "s", 1, 1, 0, 1, None)
    bad = BackfillReport("a", "s", 0, 0, 0, 0, "x")
    assert exit_code_of([]) == 0
    assert exit_code_of([good]) == 0
    assert exit_code_of([good, bad]) == 1


def _contexts(caplog: pytest.LogCaptureFixture, event: str) -> list[dict[str, Any]]:
    return [
        dict(getattr(record, "ctx", {}))
        for record in caplog.records
        if record.getMessage() == event
    ]


def test_status_reports_range_and_gaps(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    ctx = _context(tmp_path)
    opened = open_store(ctx.settings.db_url)
    kept = [i for i in range(10) if i not in (3, 4, 7)]
    points = [Point(T + i * H, T + i * H, 1.0, None) for i in kept]
    opened.series.upsert_points(OI.metric, "BTC", points)
    opened.close()
    with caplog.at_level(logging.INFO):
        assert run_status(ctx, StatusArgs()) == 0
    (row,) = _contexts(caplog, "series_coverage")
    assert (row["series"], row["rows"], row["missing"]) == (OI.key, 7, 3)
    assert row["coverage_pct"] == 70.0
    assert row["largest_gap_h"] == 2.0
    assert row["first"] == "2024-03-01T00:00Z"
    assert row["largest_gaps"][0] == "2024-03-01T03:00Z 至 2024-03-01T05:00Z（缺 2 格）"
    assert row["gap_count"] == 2


def test_status_of_an_empty_database_says_so(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        assert run_status(_context(tmp_path), StatusArgs()) == 0
    assert len(_contexts(caplog, "series_coverage_empty")) == 1


def test_coverage_is_null_when_the_expected_count_is_unknown() -> None:
    assert coverage_pct(SeriesCoverage("points:p2.regime", 5, 0, 1, None, None)) is None
    assert coverage_pct(SeriesCoverage("points:x", 0, None, None, 0, 0)) is None


# --- 来源装配 ---------------------------------------------------------------


async def test_every_source_is_built_with_unique_names_and_registered_series() -> None:
    sources = build_sources(Settings())
    names = [source.name for source in sources]
    assert names == [
        "binance", "bybit", "okx", "coinbase", "deribit", "stable", "bitview", "hyperliquid",
    ]  # fmt: skip
    keys = [item.key for source in sources for item in source.series("BTC")]
    assert len(keys) == len(set(keys)) == 23
    for source in sources:
        await source.aclose()
