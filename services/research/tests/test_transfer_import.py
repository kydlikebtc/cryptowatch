"""导入：长回放产物（整批成功或整批不入库）与线上面板（重复导入以新值覆盖）。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

import research.transfer as transfer
from quant.exchange import (
    EVENTS_FILE,
    METRICS_FILE,
    SUMMARY_FILE,
    MetricLine,
    encode_event,
    encode_metric,
)
from quant.series import DAY_MS, HOUR_MS, Point
from research.commands import CommandContext, ImportP2Args, ImportPanelArgs
from research.errors import ResearchError

from .transfer_helpers import (
    EVENTS,
    METRICS,
    PIVOTS,
    T0,
    Products,
    context,
    event,
    file_store,
    panel_line,
    write_panel,
    write_products,
)

FAR = T0 + 100 * DAY_MS
PANEL_ID = "live-BTC-factors-v1"


def _import(tmp_path: Path) -> CommandContext:
    ctx = context(tmp_path)
    assert transfer.run_import_p2(ctx, ImportP2Args(tmp_path / "p2")) == 0
    return ctx


def test_products_land_in_their_tables(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    write_products(tmp_path / "p2")
    store = file_store(_import(tmp_path))
    assert store.events.events(0, FAR) == EVENTS
    assert store.events.pivots("small", 0, FAR) == PIVOTS[:1]
    assert store.events.pivots("mid", 0, FAR) == PIVOTS[1:]
    for line in METRICS:
        assert store.series.read_points(line.metric, "BTC", 0, FAR) == (line.point,)
    store.close()
    skipped = [r for r in caplog.records if r.getMessage() == "replay_rule_skipped"]
    assert [r.ctx["rule_id"] for r in skipped] == ["liq_burst"]  # type: ignore[attr-defined]


def test_import_is_repeatable(tmp_path: Path) -> None:
    write_products(tmp_path / "p2")
    _import(tmp_path)
    store = file_store(_import(tmp_path))
    assert len(store.events.events(0, FAR)) == 2
    store.close()


def _nothing_stored(ctx: CommandContext) -> None:
    store = file_store(ctx)
    assert store.events.events(0, FAR) == ()
    assert store.events.pivots("small", 0, FAR) == ()
    assert store.series.coverage("BTC") == ()
    store.close()


BAD_METRIC = encode_metric(MetricLine("opt.gex_usd", Point(T0, T0, 1.0, None)))
UNKNOWN_METRIC = encode_metric(MetricLine("p2.unknown", Point(T0, T0, 1.0, None)))


@pytest.mark.parametrize(
    ("products", "reason"),
    [
        (Products(events=[encode_event(EVENTS[0]), "{broken"]), f"{EVENTS_FILE}.*第 2 行"),
        (Products(events=[encode_event(replace(EVENTS[0], source="live"))]), "replay"),
        (Products(metrics=[encode_metric(METRICS[0]), "[]"]), f"{METRICS_FILE}.*第 2 行"),
        (Products(metrics=[BAD_METRIC]), "p2"),
        (Products(metrics=[UNKNOWN_METRIC]), "p2.unknown"),
        (Products(pivots=["", ""]), "第 1 行"),
    ],
)
def test_one_bad_line_keeps_everything_out(tmp_path: Path, products: Products, reason: str) -> None:
    write_products(tmp_path / "p2", products)
    ctx = context(tmp_path)
    with pytest.raises(ResearchError, match=reason):
        transfer.run_import_p2(ctx, ImportP2Args(tmp_path / "p2"))
    _nothing_stored(ctx)


def test_content_that_does_not_match_the_summary_is_refused(tmp_path: Path) -> None:
    write_products(tmp_path / "p2")
    (tmp_path / "p2" / EVENTS_FILE).write_text(encode_event(event(7)) + "\n", encoding="utf-8")
    ctx = context(tmp_path)
    with pytest.raises(ResearchError, match="校验"):
        transfer.run_import_p2(ctx, ImportP2Args(tmp_path / "p2"))
    _nothing_stored(ctx)


@pytest.mark.parametrize("name", [SUMMARY_FILE, EVENTS_FILE])
def test_incomplete_directory_is_refused(tmp_path: Path, name: str) -> None:
    write_products(tmp_path / "p2")
    (tmp_path / "p2" / name).unlink()
    with pytest.raises(ResearchError, match=name):
        transfer.run_import_p2(context(tmp_path), ImportP2Args(tmp_path / "p2"))


def test_other_symbol_is_refused(tmp_path: Path) -> None:
    write_products(tmp_path / "p2", symbol="ETH")
    with pytest.raises(ResearchError, match="ETH"):
        transfer.run_import_p2(context(tmp_path), ImportP2Args(tmp_path / "p2"))


def test_events_of_an_older_rule_version_are_called_out(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """仓储只能按主键覆盖：换过规则版本后，旧版本独有的事件会留在库里，必须让人看见。"""
    write_products(tmp_path / "p2", Products(events=[encode_event(event(9, version="s1"))]))
    _import(tmp_path)
    assert not [r for r in caplog.records if r.getMessage() == "replay_versions_mixed"]
    write_products(tmp_path / "p2")
    _import(tmp_path)
    found = [r for r in caplog.records if r.getMessage() == "replay_versions_mixed"]
    assert found
    assert found[-1].ctx["versions"] == {"s1": 1, "s2": 2}  # type: ignore[attr-defined]


# ---------------------------------------------------------------- 线上面板
def _import_panel(tmp_path: Path) -> CommandContext:
    ctx = context(tmp_path)
    assert transfer.run_import_panel(ctx, ImportPanelArgs(tmp_path / "panel.jsonl")) == 0
    return ctx


def test_live_panel_is_stored_and_overwritten_on_reimport(tmp_path: Path) -> None:
    hour = T0 + HOUR_MS
    write_panel(tmp_path / "panel.jsonl", [panel_line("a", T0, 1.0), panel_line("a", hour, None)])
    _import_panel(tmp_path)
    later = T0 + 8 * HOUR_MS
    write_panel(tmp_path / "panel.jsonl", [panel_line("a", hour, 2.0), panel_line("a", later, 3.0)])
    store = file_store(_import_panel(tmp_path))
    meta = store.panels.meta(PANEL_ID)
    assert meta is not None
    assert (meta.origin, meta.from_ms, meta.to_ms) == ("live", T0, later), "区间取并集"
    values = store.panels.factor(PANEL_ID, "a", T0, later)
    assert [(v.ts_ms, v.raw) for v in values] == [(T0, 1.0), (hour, 2.0), (later, 3.0)]
    store.close()


def test_only_live_cells_are_taken(tmp_path: Path) -> None:
    """线上库里还有回灌来的基线格（seed）：它们本来就出自研究库，不能冒充线上记录。"""
    lines = [panel_line("a", T0, 1.0, origin="seed"), panel_line("b", T0, 2.0)]
    write_panel(tmp_path / "panel.jsonl", lines)
    store = file_store(_import_panel(tmp_path))
    (row,) = store.panels.rows(PANEL_ID, T0, T0)
    assert [v.factor_id for v in row.values] == ["b"]
    store.close()


def test_factor_set_versions_become_separate_panels(tmp_path: Path) -> None:
    lines = [panel_line("a", T0, 1.0), panel_line("a", T0 + HOUR_MS, 2.0, factor_set="factors-v2")]
    write_panel(tmp_path / "panel.jsonl", lines)
    store = file_store(_import_panel(tmp_path))
    assert store.panels.meta(PANEL_ID) is not None
    assert store.panels.meta("live-BTC-factors-v2") is not None
    store.close()


def test_file_without_note_is_accepted(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    write_panel(tmp_path / "panel.jsonl", [panel_line("a", T0, 1.0)], meta=False)
    _import_panel(tmp_path)
    assert [r for r in caplog.records if r.getMessage() == "panel_note_missing"]


@pytest.mark.parametrize(
    ("lines", "reason"),
    [
        ([], "没有"),
        ([panel_line("a", T0, 1.0, origin="seed")], "没有"),
        ([panel_line("a", T0, 1.0, symbol="ETH")], "ETH"),
    ],
)
def test_unusable_panels_are_refused(tmp_path: Path, lines: list, reason: str) -> None:  # type: ignore[type-arg]
    write_panel(tmp_path / "panel.jsonl", lines)
    with pytest.raises(ResearchError, match=reason):
        _import_panel(tmp_path)


def test_tampered_panel_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "panel.jsonl"
    write_panel(path, [panel_line("a", T0, 1.0)])
    path.write_text(path.read_text(encoding="utf-8").replace("1.0", "1.5"), encoding="utf-8")
    with pytest.raises(ResearchError, match="校验"):
        _import_panel(tmp_path)


def test_missing_panel_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ResearchError, match=r"panel\.jsonl"):
        _import_panel(tmp_path)
