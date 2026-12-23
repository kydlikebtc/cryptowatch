"""线上面板导出：只导实时算出来的格、版本对得上、行数与校验和写进旁挂说明。"""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path

import pytest

from market.p4._exchange_io import ExchangeFileError
from market.p4._panel_export import export_panel
from market.p4.panel_job import load_factors
from market.p4.storage import P4Store, open_p4_store
from market.storage.repo import MarketRepo
from quant.exchange import PanelLine, decode_panel_line, lines_checksum, panel_meta_name
from quant.exchange import parse_panel_meta as parse_meta
from quant.factors.spec import FactorSet, FactorSpec, FactorValue

from .helpers import DAY, HOUR, SYMBOL, T0

FACTORS = load_factors(None)
FIRST, SECOND = FACTORS.factors[:2]
NOW = T0 + 90 * DAY


def cell(spec: FactorSpec, ts_ms: int, raw: float = 1.5) -> FactorValue:
    return FactorValue(
        factor_id=spec.id, version=spec.version, ts_ms=ts_ms, official=ts_ms % (4 * HOUR) == 0,
        raw=raw, cat=None, norm=0.5, coverage=1.0, baseline_n=3, seed_share=0.25, reason=None,
        as_of_ms=ts_ms,
    )  # fmt: skip


def read(path: Path) -> list[PanelLine]:
    return [decode_panel_line(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_rows_are_live_cells_in_time_order(store: P4Store, tmp_path: Path) -> None:
    grid = [T0 + i * HOUR for i in range(3)]
    for ts_ms in reversed(grid):
        store.upsert_factor_values([cell(SECOND, ts_ms), cell(FIRST, ts_ms, 2.0)], "live")
    out = tmp_path / "deep" / "panel.jsonl"
    note = export_panel(store, FACTORS, (T0 - 1, T0 + DAY), out, NOW)

    lines = read(out)
    assert [line.value.ts_ms for line in lines] == [ts for ts in grid for _ in range(2)]
    assert {line.origin for line in lines} == {"live"}
    assert {line.symbol for line in lines} == {SYMBOL}
    assert {line.factor_set_version for line in lines} == {FACTORS.factor_set_version}
    assert {line.value for line in lines if line.value.factor_id == FIRST.id} == {
        cell(FIRST, ts_ms, 2.0) for ts_ms in grid
    }
    raw = out.read_text(encoding="utf-8").splitlines()
    assert (note.rows, note.checksum) == (6, lines_checksum(raw))
    assert (note.first_ms, note.last_ms, note.created_ms) == (grid[0], grid[-1], NOW)
    text = out.with_name(panel_meta_name(out.name)).read_text(encoding="utf-8")
    assert parse_meta(text) == note


def test_window_is_open_closed(store: P4Store, tmp_path: Path) -> None:
    store.upsert_factor_values([cell(FIRST, T0 + i * HOUR) for i in range(4)], "live")
    note = export_panel(store, FACTORS, (T0, T0 + 2 * HOUR), tmp_path / "p.jsonl", NOW)
    assert (note.first_ms, note.last_ms) == (T0 + HOUR, T0 + 2 * HOUR)


def test_long_spans_are_read_in_pieces_without_losing_any(store: P4Store, tmp_path: Path) -> None:
    grid = [T0 + i * DAY for i in range(80)]
    store.upsert_factor_values([cell(FIRST, ts_ms) for ts_ms in grid], "live")
    out = tmp_path / "p.jsonl"
    export_panel(store, FACTORS, (T0 - 1, grid[-1]), out, NOW)
    assert [line.value.ts_ms for line in read(out)] == grid


def test_seeded_and_recomputed_cells_stay_home(
    store: P4Store, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    store.upsert_factor_values([cell(FIRST, T0)], "seed")
    store.upsert_factor_values([cell(FIRST, T0 + HOUR)], "replay")
    store.upsert_factor_values([cell(FIRST, T0 + 2 * HOUR)], "live")
    note = export_panel(store, FACTORS, (T0 - 1, T0 + DAY), tmp_path / "p.jsonl", NOW)
    assert (note.rows, note.first_ms) == (1, T0 + 2 * HOUR)


def test_cells_of_other_factor_versions_are_left_out_loudly(
    store: P4Store, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """库里不记因子集版本：旧版本因子的格没法标对版本，不许冒充当前因子集。"""
    caplog.set_level(logging.WARNING)
    old = replace(cell(FIRST, T0), version=FIRST.version + 7)
    store.upsert_factor_values([old, cell(FIRST, T0), cell(SECOND, T0)], "live")
    note = export_panel(store, FACTORS, (T0 - 1, T0), tmp_path / "p.jsonl", NOW)
    assert note.rows == 2
    (record,) = [r for r in caplog.records if r.getMessage() == "panel_export_skipped_versions"]
    assert record.ctx["cells"] == {f"{FIRST.id}@{old.version}": 1}  # type: ignore[attr-defined]


def test_other_symbols_are_invisible(repo: MarketRepo, store: P4Store, tmp_path: Path) -> None:
    open_p4_store(repo, "ETH", T0).upsert_factor_values([cell(FIRST, T0)], "live")
    with pytest.raises(ExchangeFileError, match="没有线上"):
        export_panel(store, FACTORS, (T0 - 1, T0), tmp_path / "p.jsonl", NOW)
    assert not list(tmp_path.iterdir()), "没有东西可导就不留文件"


@pytest.mark.parametrize("window", [(T0, T0), (T0, T0 - 1)])
def test_window_must_be_forward(store: P4Store, tmp_path: Path, window: tuple[int, int]) -> None:
    with pytest.raises(ExchangeFileError, match="区间"):
        export_panel(store, FACTORS, window, tmp_path / "p.jsonl", NOW)


def test_a_file_in_the_way_is_reported(store: P4Store, tmp_path: Path) -> None:
    store.upsert_factor_values([cell(FIRST, T0)], "live")
    (tmp_path / "busy").write_text("x", encoding="utf-8")
    with pytest.raises(ExchangeFileError, match="busy"):
        export_panel(store, FACTORS, (T0 - 1, T0), tmp_path / "busy" / "p.jsonl", NOW)


def test_the_factor_set_is_the_one_the_panel_uses() -> None:
    assert isinstance(FACTORS, FactorSet)
    assert FACTORS.factor_set_version
