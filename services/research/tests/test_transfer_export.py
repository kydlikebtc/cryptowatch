"""导出：K 线与点序列目录、面板文件。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

import research.transfer as transfer
from quant.exchange import (
    MANIFEST_FILE,
    data_hash,
    decode_bar,
    decode_panel_line,
    decode_point,
    lines_checksum,
    panel_meta_name,
    parse_manifest,
    parse_panel_meta,
)
from quant.factors.panel import PanelRow
from quant.factors.spec import load_factor_set
from quant.series import HOUR_MS, OFFICIAL_STEP_MS, is_official
from research.commands import ExportBarsArgs, ExportPanelArgs
from research.errors import ResearchError, StorageError
from research.storage.engine import ResearchStore
from research.storage.panels import PanelMeta
from research.study._rules import study_rules

from .transfer_helpers import NOW, T0, context, file_store, make_bars, panel_line, seed_history

END = T0 + 48 * HOUR_MS


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def test_directory_holds_every_series_and_a_matching_manifest(
    store: ResearchStore, tmp_path: Path
) -> None:
    seed_history(store)
    out = tmp_path / "nested" / "export"
    manifest = transfer.export_bars(store, "BTC", T0, END, out, NOW)
    assert parse_manifest((out / MANIFEST_FILE).read_text(encoding="utf-8")) == manifest
    assert (manifest.symbol, manifest.from_ms, manifest.to_ms, manifest.created_ms) == (
        "BTC", T0, END, NOW,
    )  # fmt: skip
    assert {p.name for p in out.iterdir()} == {MANIFEST_FILE, *(f.file for f in manifest.series)}
    for entry in manifest.series:
        lines = _lines(out / entry.file)
        assert (len(lines), lines_checksum(lines)) == (entry.rows, entry.checksum)
    assert manifest.data_hash == data_hash(manifest.series)


def test_exported_rows_decode_back_to_the_stored_ones(store: ResearchStore, tmp_path: Path) -> None:
    seed_history(store)
    manifest = transfer.export_bars(store, "BTC", T0, END, tmp_path / "e", NOW)
    entries = {(f.venue, f.metric): f for f in manifest.series}
    perp = entries["binance", None]
    assert [decode_bar(line, "15m") for line in _lines(tmp_path / "e" / perp.file)] == (
        make_bars("15m", 192)
    )
    assert (perp.first_ms, perp.last_ms) == (T0, END - 15 * 60_000)
    bybit = decode_bar(_lines(tmp_path / "e" / entries["bybit", None].file)[0], "1h")
    assert bybit.buy_base is None, "没有买卖量写 null，不写 0"
    oi = entries[None, "oi_base:bybit"]
    points = [decode_point(line) for line in _lines(tmp_path / "e" / oi.file)]
    assert points == list(store.series.read_points("oi_base:bybit", "BTC", T0, END))


def test_range_is_open_closed_by_availability(store: ResearchStore, tmp_path: Path) -> None:
    seed_history(store)
    start, end = T0 + HOUR_MS, T0 + 3 * HOUR_MS
    manifest = transfer.export_bars(store, "BTC", start, end, tmp_path / "e", NOW)
    entries = {(f.venue, f.metric): f for f in manifest.series}
    assert entries["bybit", None].rows == 2
    assert entries["bybit", None].first_ms == start, "收盘在起点的那根不算"
    assert entries[None, "oi_base:bybit"].first_ms == T0 + 2 * HOUR_MS
    empty = entries[None, "dvol"]
    assert (empty.rows, empty.first_ms, empty.last_ms) == (0, None, None)


def test_same_data_gives_the_same_hash_and_bytes(store: ResearchStore, tmp_path: Path) -> None:
    seed_history(store)
    first = transfer.export_bars(store, "BTC", T0, END, tmp_path / "a", NOW)
    second = transfer.export_bars(store, "BTC", T0, END, tmp_path / "b", NOW + 1)
    assert first.data_hash == second.data_hash
    for entry in first.series:
        assert (tmp_path / "a" / entry.file).read_bytes() == (
            tmp_path / "b" / entry.file
        ).read_bytes()


def test_imported_p2_series_are_not_sent_back(store: ResearchStore, tmp_path: Path) -> None:
    """`p2.*` 是用上一次导出算出来的：再导回去只会让同一份行情的指纹变掉。"""
    seed_history(store)
    manifest = transfer.export_bars(store, "BTC", T0, END, tmp_path / "e", NOW)
    assert all(not (f.metric or "").startswith("p2.") for f in manifest.series)


def test_non_empty_directory_is_refused(store: ResearchStore, tmp_path: Path) -> None:
    seed_history(store)
    (tmp_path / "keep.txt").write_text("x", encoding="utf-8")
    with pytest.raises(ResearchError, match="非空"):
        transfer.export_bars(store, "BTC", T0, END, tmp_path, NOW)
    assert [p.name for p in tmp_path.iterdir()] == ["keep.txt"]


def test_failed_export_leaves_no_manifest(
    store: ResearchStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_history(store)

    def boom(*_: object) -> None:
        raise StorageError("读库失败")

    monkeypatch.setattr(type(store.series), "read_points", boom)
    with pytest.raises(StorageError):
        transfer.export_bars(store, "BTC", T0, END, tmp_path / "e", NOW)
    assert not (tmp_path / "e" / MANIFEST_FILE).exists()


@pytest.mark.parametrize("span", [(END, END), (END, T0)])
def test_empty_range_is_refused(
    store: ResearchStore, tmp_path: Path, span: tuple[int, int]
) -> None:
    with pytest.raises(ResearchError, match="区间"):
        transfer.export_bars(store, "BTC", *span, tmp_path / "e", NOW)


def test_unknown_symbol_is_refused(store: ResearchStore, tmp_path: Path) -> None:
    with pytest.raises(ResearchError, match="没有"):
        transfer.export_bars(store, "ETH", T0, END, tmp_path / "e", NOW)


def test_unwritable_target_is_a_research_error(store: ResearchStore, tmp_path: Path) -> None:
    seed_history(store)
    (tmp_path / "file").write_text("x", encoding="utf-8")
    with pytest.raises(ResearchError):
        transfer.export_bars(store, "BTC", T0, END, tmp_path / "file" / "sub", NOW)


def test_export_bars_command(tmp_path: Path) -> None:
    ctx = context(tmp_path)
    opened = file_store(ctx)
    seed_history(opened)
    opened.close()
    assert transfer.run_export_bars(ctx, ExportBarsArgs(T0, END, tmp_path / "out")) == 0
    manifest = parse_manifest((tmp_path / "out" / MANIFEST_FILE).read_text(encoding="utf-8"))
    assert manifest.created_ms == NOW, "时刻来自注入的时钟"


@pytest.mark.parametrize(("extra_ms", "past"), [(0, False), (1, True)])
def test_range_past_the_dev_end_is_marked_in_the_manifest(
    store: ResearchStore, tmp_path: Path, caplog: pytest.LogCaptureFixture, extra_ms: int,
    past: bool,
) -> None:  # fmt: skip
    """导出日期越过开发区终点：不拒绝，但清单里有明确标记，日志有警告。"""
    seed_history(store)
    dev_end_ms = study_rules().dev_end_ms
    transfer.export_bars(store, "BTC", T0, dev_end_ms + extra_ms, tmp_path / "e", NOW)
    manifest = parse_manifest((tmp_path / "e" / MANIFEST_FILE).read_text(encoding="utf-8"))
    assert (manifest.dev_end_ms, manifest.past_dev_end) == (dev_end_ms, past)
    assert ("export_past_dev_end" in caplog.text) is past


# ---------------------------------------------------------------- 面板
FACTORS = load_factor_set()
SEED = next(f for f in FACTORS.factors if f.seedable)
PLAIN = next(f for f in FACTORS.factors if not f.seedable)
GRID = -(-T0 // OFFICIAL_STEP_MS) * OFFICIAL_STEP_MS


def _seed_panel(store: ResearchStore, *, version: str = FACTORS.factor_set_version) -> None:
    store.panels.save_meta(
        PanelMeta("p1", "BTC", "seed", version, "h", GRID, GRID + OFFICIAL_STEP_MS, 1)
    )
    for ts_ms in (GRID, GRID + HOUR_MS, GRID + OFFICIAL_STEP_MS):
        values = (
            panel_line(SEED.id, ts_ms, 1.5, version=SEED.version).value,
            panel_line(PLAIN.id, ts_ms, None, version=PLAIN.version).value,
        )
        store.panels.save_rows("p1", [PanelRow("BTC", ts_ms, is_official(ts_ms), version, values)])
    older = replace(panel_line(SEED.id, GRID, 9.0).value, version=SEED.version + 1)
    store.panels.save_rows("p1", [PanelRow("BTC", GRID, True, version, (older,))])


def _export_panel(tmp_path: Path, *, seedable: bool, panel_id: str = "p1", **seed: str) -> Path:
    ctx = context(tmp_path)
    opened = file_store(ctx)
    _seed_panel(opened, **seed)
    opened.close()
    out = tmp_path / "out" / "panel.jsonl"
    assert transfer.run_export_panel(ctx, ExportPanelArgs(panel_id, seedable, out)) == 0
    return out


@pytest.mark.parametrize("version", ["factors-v1", "factors-v2"])
def test_seedable_factors_follow_the_panels_own_factor_set(tmp_path: Path, version: str) -> None:
    """第 2 版新设为可回灌的因子，只在第 2 版的面板里导得出来。"""
    ctx = context(tmp_path)
    opened = file_store(ctx)
    opened.panels.save_meta(PanelMeta("p1", "BTC", "seed", version, "h", GRID, GRID, 1))
    values = tuple(panel_line(i, GRID, 1.0).value for i in ("P_funding_8h", "E_btc_qqq"))
    opened.panels.save_rows("p1", [PanelRow("BTC", GRID, True, version, values)])
    opened.close()
    out = tmp_path / "seed.jsonl"
    transfer.run_export_panel(ctx, ExportPanelArgs("p1", True, out))
    found = {decode_panel_line(line).value.factor_id for line in _lines(out)}
    assert found == ({"P_funding_8h", "E_btc_qqq"} if version == "factors-v2" else {"P_funding_8h"})


@pytest.mark.parametrize(("offset", "past"), [(0, False), (OFFICIAL_STEP_MS, True)])
def test_panel_past_the_dev_end_is_marked(tmp_path: Path, offset: int, past: bool) -> None:
    ts_ms = study_rules().dev_end_ms + offset
    ctx = context(tmp_path)
    opened = file_store(ctx)
    opened.panels.save_meta(PanelMeta("p1", "BTC", "live", "factors-v1", "h", ts_ms, ts_ms, 1))
    row = PanelRow("BTC", ts_ms, True, "factors-v1", (panel_line(SEED.id, ts_ms, 1.0).value,))
    opened.panels.save_rows("p1", [row])
    opened.close()
    out = tmp_path / "panel.jsonl"
    transfer.run_export_panel(ctx, ExportPanelArgs("p1", False, out))
    note = parse_panel_meta(out.with_name(panel_meta_name(out.name)).read_text(encoding="utf-8"))
    assert (note.dev_end_ms, note.past_dev_end) == (study_rules().dev_end_ms, past)


def test_full_panel_export_carries_origin_and_note(tmp_path: Path) -> None:
    out = _export_panel(tmp_path, seedable=False)
    lines = _lines(out)
    decoded = [decode_panel_line(line) for line in lines]
    assert len(decoded) == 7
    assert {(d.symbol, d.origin, d.factor_set_version) for d in decoded} == {
        ("BTC", "seed", FACTORS.factor_set_version)
    }
    assert [d.value.ts_ms for d in decoded] == sorted(d.value.ts_ms for d in decoded)
    note = parse_panel_meta(out.with_name(panel_meta_name(out.name)).read_text(encoding="utf-8"))
    assert (note.rows, note.checksum, note.first_ms, note.created_ms) == (
        7, lines_checksum(lines), GRID, NOW,
    )  # fmt: skip


def test_seedable_export_keeps_current_version_official_cells_only(tmp_path: Path) -> None:
    decoded = [decode_panel_line(line) for line in _lines(_export_panel(tmp_path, seedable=True))]
    assert [(d.value.factor_id, d.value.version, d.value.ts_ms) for d in decoded] == [
        (SEED.id, SEED.version, GRID), (SEED.id, SEED.version, GRID + OFFICIAL_STEP_MS),
    ]  # fmt: skip


def test_panel_export_can_be_repeated(tmp_path: Path) -> None:
    out = _export_panel(tmp_path, seedable=False)
    before = out.read_bytes()
    assert transfer.run_export_panel(context(tmp_path), ExportPanelArgs("p1", False, out)) == 0
    assert out.read_bytes() == before


def test_missing_panel_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ResearchError, match="面板不存在"):
        transfer.run_export_panel(
            context(tmp_path), ExportPanelArgs("nope", False, tmp_path / "f.jsonl")
        )
    assert not (tmp_path / "f.jsonl").exists()


def test_seedable_export_needs_the_current_factor_set(tmp_path: Path) -> None:
    """哪些因子可以回灌写在规则文件里；面板来自别的因子集版本时判断不了。"""
    with pytest.raises(ResearchError, match="因子集"):
        _export_panel(tmp_path, seedable=True, version="factors-v0")
