"""`panel build`：落库与登记、断点续算与一口气算完相同、数据版本变了就拒绝。"""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from common.clock import FixedClock
from quant.asof import AsOf
from quant.exchange import data_hash
from quant.factors.panel import NoBaseline, PanelRow, build_row
from quant.factors.spec import FactorSet
from quant.series import DAY_MS, HOUR_MS, Bar, Point, Tf
from research import _panel_store
from research._factor_sets import RESEARCH_FACTOR_SET, research_factor_set
from research._panel_series import fingerprint, parse_key, used_series
from research.cli import main
from research.commands import CommandContext, PanelBuildArgs
from research.config import Settings
from research.errors import StorageError, StudyError
from research.panel import panel_id_of, run_panel_build, series_data_hash
from research.reader import ResearchReader
from research.storage.engine import ResearchStore, open_store
from research.storage.panels import PanelRepo

from .panel_world import M15, STEP, T0, build_world

DAYS = 60
FROM = T0 + 50 * DAY_MS
TO = T0 + DAYS * DAY_MS
CELLS = 10 * 6 + 1
FACTORS = research_factor_set()


@pytest.fixture(scope="module")
def seeded(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("panel") / "research.db"
    store = open_store(f"sqlite:///{path}")
    build_world(DAYS).save(store)
    store.close()
    return path


@pytest.fixture
def ctx(seeded: Path, tmp_path: Path) -> CommandContext:
    copy = tmp_path / "research.db"
    for name in (seeded, seeded.with_name("research.db-wal")):
        if name.exists():
            shutil.copy(name, copy.with_name(name.name))
    settings = Settings(RESEARCH_DB_URL=f"sqlite:///{copy}", RESEARCH_DATA_DIR=tmp_path / "out")
    return CommandContext(settings, FixedClock(TO + DAY_MS))


@pytest.fixture
def opened(ctx: CommandContext) -> Iterator[ResearchStore]:
    store = open_store(ctx.settings.db_url)
    yield store
    store.close()


def _later(ctx: CommandContext, ms: int = 1000) -> CommandContext:
    return CommandContext(ctx.settings, FixedClock(ctx.clock.now_ms() + ms))


def _rows(store: ResearchStore, panel_id: str) -> tuple[PanelRow, ...]:
    return store.panels.rows(panel_id, FROM, TO)


def _report(ctx: CommandContext) -> dict[str, Any]:
    (path,) = ctx.settings.runs_dir.glob("panel-*/report.json")
    loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


def test_build_writes_every_cell_registers_the_run_and_reports_coverage(
    ctx: CommandContext, opened: ResearchStore
) -> None:
    assert run_panel_build(ctx, PanelBuildArgs(FROM - 1, TO + 5, None)) == 0
    digest = series_data_hash(opened.series, "BTC", FACTORS, TO)
    panel_id = panel_id_of(RESEARCH_FACTOR_SET, digest)
    assert panel_id == f"factors-v2-{digest[:12]}", "新建面板一律用研究侧登记的那一版"
    meta = opened.panels.meta(panel_id)
    assert meta is not None
    assert (meta.from_ms, meta.to_ms, meta.origin, meta.data_hash) == (FROM, TO, "seed", digest)
    rows = _rows(opened, panel_id)
    assert [row.ts_ms for row in rows] == list(range(FROM, TO + 1, STEP))
    assert all(len(row.values) == len(FACTORS.factors) for row in rows)
    report = _report(ctx)
    assert report["head"]["lines"][0].startswith("本次检验了 0 个假设")
    assert (report["cells_written"], report["head"]["n_bars"]) == (CELLS, CELLS)
    coverage = {row["factor_id"]: row for row in report["coverage"]}
    assert coverage["S_mom_24h"]["with_norm"] == CELLS
    assert coverage["O_maxpain_pull"]["with_value"] == 0
    assert coverage["O_maxpain_pull"]["missing"] == {"no_data": CELLS}
    assert coverage["F_taker_ratio_4h"]["missing"] == {"short_baseline": CELLS}


def test_a_cell_equals_the_online_computation(ctx: CommandContext, opened: ResearchStore) -> None:
    """面板里的原始值，等于直接用线上同一份函数对库里数据单独算这一格。"""
    run_panel_build(ctx, PanelBuildArgs(FROM, TO, "p"))
    row = _rows(opened, "p")[37]
    view = AsOf(ResearchReader(opened.series, "BTC"), row.ts_ms, strict=True)
    alone = {v.factor_id: v for v in build_row(view, row.ts_ms, FACTORS, NoBaseline()).values}
    for value in row.values:
        want = alone[value.factor_id]
        assert (value.raw, value.cat, value.as_of_ms) == (want.raw, want.cat, want.as_of_ms)


def test_interrupted_build_resumes_to_the_same_result(
    ctx: CommandContext, opened: ResearchStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_panel_build(ctx, PanelBuildArgs(FROM, TO, "whole"))
    monkeypatch.setattr(_panel_store, "_BATCH_CELLS", 7)
    save, calls = PanelRepo.save_rows, iter(range(100))

    def flaky(self: PanelRepo, panel_id: str, rows: Sequence[PanelRow]) -> int:
        if next(calls) == 3:
            raise StorageError("磁盘满了")
        return save(self, panel_id, rows)

    monkeypatch.setattr(PanelRepo, "save_rows", flaky)
    with pytest.raises(StorageError, match="磁盘满了"):
        run_panel_build(_later(ctx), PanelBuildArgs(FROM, TO, "resumed"))
    half = opened.panels.meta("resumed")
    assert half is not None
    assert half.to_ms == FROM + 20 * STEP, "只声明真正写下的那一段"
    assert run_panel_build(_later(ctx, 2000), PanelBuildArgs(FROM, TO, "resumed")) == 0
    assert _rows(opened, "resumed") == _rows(opened, "whole")


def test_rerunning_a_finished_panel_computes_nothing(
    ctx: CommandContext, opened: ResearchStore
) -> None:
    run_panel_build(ctx, PanelBuildArgs(FROM, TO, "p"))
    before = _rows(opened, "p")
    again = _later(ctx)
    run_panel_build(again, PanelBuildArgs(FROM, TO, "p"))
    assert _rows(opened, "p") == before
    reports = sorted(ctx.settings.runs_dir.glob("panel-*/report.json"))
    assert [json.loads(p.read_text())["cells_written"] for p in reports] == [CELLS, 0]
    assert json.loads(reports[1].read_text())["head"]["n_bars"] == CELLS


def test_changed_data_or_an_earlier_start_is_refused(
    ctx: CommandContext, opened: ResearchStore
) -> None:
    run_panel_build(ctx, PanelBuildArgs(FROM, TO, "p"))
    with pytest.raises(StorageError, match="起点"):
        run_panel_build(_later(ctx), PanelBuildArgs(FROM - STEP, TO, "p"))
    opened.series.upsert_points("dvol", "BTC", [Point(T0, T0, 99.0, None)])
    with pytest.raises(StorageError, match="数据哈希"):
        run_panel_build(_later(ctx, 2000), PanelBuildArgs(FROM, TO, "p"))


def test_prefix_invariance_holds_through_the_database(tmp_path: Path) -> None:
    """库里只有截至 T 的数据时算出的面板，等于全量数据算出的面板的前半段。"""
    world, cut = build_world(DAYS), FROM + 5 * DAY_MS
    panels = []
    for name, part in (("full", world), ("cut", world.until(cut))):
        url = f"sqlite:///{tmp_path / name}.db"
        store = open_store(url)
        part.save(store)
        settings = Settings(RESEARCH_DB_URL=url, RESEARCH_DATA_DIR=tmp_path / name)
        run_panel_build(CommandContext(settings, FixedClock(TO)), PanelBuildArgs(FROM, TO, "p"))
        panels.append(_rows(store, "p"))
        store.close()
    full, prefix = panels
    assert prefix[-1].ts_ms == cut, "末格就是最后一根 K 线收盘的那一刻"
    assert tuple(row for row in full if row.ts_ms <= cut) == prefix


def test_span_is_clipped_to_the_available_bars(ctx: CommandContext, opened: ResearchStore) -> None:
    run_panel_build(ctx, PanelBuildArgs(TO - DAY_MS, TO + 400 * DAY_MS, "p"))
    meta = opened.panels.meta("p")
    assert meta is not None
    assert (meta.from_ms, meta.to_ms) == (TO - DAY_MS, TO)


def test_no_bars_at_all_is_an_error(tmp_path: Path, ctx: CommandContext) -> None:
    empty = Settings(RESEARCH_DB_URL="sqlite://", RESEARCH_DATA_DIR=tmp_path)
    with pytest.raises(StudyError, match="backfill"):
        run_panel_build(CommandContext(empty, ctx.clock), PanelBuildArgs(FROM, TO, None))
    with pytest.raises(StudyError, match="一根 K 线都没有"):
        run_panel_build(ctx, PanelBuildArgs(TO + DAY_MS, TO + 2 * DAY_MS, None))


def test_command_line_reaches_the_builder(
    ctx: CommandContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RESEARCH_DB_URL", ctx.settings.db_url)
    monkeypatch.setenv("RESEARCH_DATA_DIR", str(ctx.settings.data_dir))
    argv = ["panel", "build", "--from", str(TO - STEP), "--to", str(TO), "--panel", "p"]
    assert main(argv) == 0
    assert (
        main([*argv[:-4], "--to", str(TO + 1), "--from", str(TO - 9 * STEP), "--panel", "p"]) == 1
    )


# ---------------------------------------------------------------- 数据版本


def test_hash_tracks_only_series_up_to_the_cutoff(opened: ResearchStore) -> None:
    before = series_data_hash(opened.series, "BTC", FACTORS, TO)
    assert series_data_hash(opened.series, "BTC", FACTORS, TO) == before
    opened.series.upsert_points("dvol", "BTC", [Point(TO + 1, TO + 1, 50.0, None)])
    assert series_data_hash(opened.series, "BTC", FACTORS, TO) == before, "之后的数据不算"
    assert series_data_hash(opened.series, "BTC", FACTORS, TO + HOUR_MS) != before
    opened.series.upsert_points("dvol", "BTC", [Point(TO, TO, 50.5, None)])
    assert series_data_hash(opened.series, "BTC", FACTORS, TO) != before, "改一个值就变"


def test_hash_ignores_series_no_factor_mentions(opened: ResearchStore) -> None:
    only = FactorSet(factor_set_version="one", factors=(FACTORS.by_id()["E_onchain_cdd"],))
    before = series_data_hash(opened.series, "BTC", only, TO)
    opened.series.upsert_points("dvol", "BTC", [Point(TO, TO, 1.0, None)])
    assert series_data_hash(opened.series, "BTC", only, TO) == before
    address = parse_key("points:onchain.cdd")
    assert before == data_hash([fingerprint(opened.series, "BTC", address, TO)])


class Spy(ResearchReader):
    """记下因子实际读过的序列（换成库里的标识）。"""

    seen: set[str]

    def bars(self, venue: str, market: str, tf: Tf, start_ms: int, end_ms: int) -> tuple[Bar, ...]:
        self.seen.add(f"bars:{venue}:{market}:{'15m' if tf == '15m' else '1h'}")
        return super().bars(venue, market, tf, start_ms, end_ms)

    def points(self, metric: str, start_ms: int, end_ms: int) -> tuple[Point, ...]:
        self.seen.add(f"points:{metric}")
        return super().points(metric, start_ms, end_ms)


def test_every_series_a_factor_reads_is_part_of_the_hash(opened: ResearchStore) -> None:
    spy = Spy(opened.series, "BTC")
    spy.seen = set()
    build_row(AsOf(spy, TO, strict=True), TO, FACTORS, NoBaseline())
    assert len(spy.seen) > 20
    assert len(used_series(spy.seen, FACTORS)) == len(spy.seen)


@pytest.mark.parametrize("key", ["bars:binance:perp:4h", "bars:binance:15m", "x:y", "points:"])
def test_unknown_series_keys_are_rejected(key: str) -> None:
    with pytest.raises(ValueError, match="认不出"):
        parse_key(key)
    assert M15 == 15 * 60_000
