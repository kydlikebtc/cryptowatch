"""`pivots init`：样本行只看当时已知的数据、逐周重估与规则一致、不碰留出集。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from common.clock import FixedClock
from quant.exchange import PanelFileMeta, PivotLine, panel_meta_name, parse_panel_meta
from quant.factors.panel import PanelRow
from quant.pivots.models import load_pivot_rules
from quant.pivots.truth import ConfirmedPivot, PivotRow
from quant.series import DAY_MS, OFFICIAL_STEP_MS, TF_MS, Bar
from research.commands import CommandContext, PivotsInitArgs
from research.errors import StudyError
from research.reader import ResearchReader, aggregate
from research.storage.engine import open_store
from research.study._pivot_weekly import weekly_stats
from research.study._rules import study_rules
from research.study.pivots import build_pivot_rows, run_pivots_init
from research.study.splits import split_holdout

from . import study_world as w

RULES = load_pivot_rules()
SPLIT = split_holdout(w.T0, w.END)
STEP = OFFICIAL_STEP_MS


def zigzag(bars: Sequence[Bar], pct: float = 0.015) -> list[ConfirmedPivot]:
    """最朴素的百分比 ZigZag：从极值反向走出 `pct` 就在那根收盘时确认。"""
    out: list[ConfirmedPivot] = []
    top = low = bars[0]
    want = "high"
    for bar in bars[1:]:
        top = bar if bar.high > top.high else top
        low = bar if bar.low < low.low else low
        if want == "high" and bar.close < top.high * (1 - pct):
            out.append(ConfirmedPivot("high", top.high, top.open_ms, bar.close_ms))
            want, low = "low", bar
        elif want == "low" and bar.close > low.low * (1 + pct):
            out.append(ConfirmedPivot("low", low.low, low.open_ms, bar.close_ms))
            want, top = "high", bar
    return out


def _fours(bars: Sequence[Bar]) -> tuple[Bar, ...]:
    return aggregate(bars, "4h", bars[-1].close_ms)


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Path:
    bars = w.market()
    path = w.build_file(tmp_path_factory.mktemp("pivots") / "s.db", bars, w.panel(bars))
    store = open_store(f"sqlite:///{path}")
    found = [p for p in zigzag(_fours(bars)) if p.extreme_ms >= w.T0]
    store.events.upsert_pivots(
        [PivotLine("small", p.kind, p.price, p.extreme_ms, p.confirmed_ms) for p in found]
    )
    store.close()
    return path


@pytest.fixture
def ctx(world: Path, tmp_path: Path) -> CommandContext:
    return w.context(world, tmp_path)


def _build(ctx: CommandContext, to_ms: int, kind: Any = "high") -> tuple[PivotRow, ...]:
    store = open_store(ctx.settings.db_url)
    try:
        lines = store.events.pivots("small", 0, to_ms)
        pivots = [ConfirmedPivot(p.kind, p.price, p.extreme_ms, p.confirmed_ms) for p in lines]
        panel: dict[int, PanelRow] = {
            row.ts_ms: row for row in store.panels.rows(w.PANEL_ID, w.T0, to_ms)
        }
        reader = ResearchReader(store.series, "BTC")
        return build_pivot_rows(reader, panel, pivots, kind, w.T0, to_ms, RULES)
    finally:
        store.close()


def test_every_row_is_a_new_extreme_and_decided_ones_carry_the_moment(ctx: CommandContext) -> None:
    to_ms = w.T0 + 120 * DAY_MS
    for kind in ("high", "low"):
        rows = _build(ctx, to_ms, kind)
        assert len(rows) > 50
        assert all(row.conditions[0].hit and row.kind == kind for row in rows)
        assert [row.bar_ms for row in rows] == sorted(row.bar_ms for row in rows)
        assert {row.is_pivot for row in rows} >= {True, False}
        for row in rows:
            assert (row.is_pivot is None) == (row.decided_ms is None)
            assert row.decided_ms is None or row.bar_ms + STEP <= row.decided_ms <= to_ms


def test_conditions_without_long_history_stay_null_not_false(ctx: CommandContext) -> None:
    for row in _build(ctx, w.T0 + 60 * DAY_MS):
        absent = [c for c in row.conditions if c.id in ("X5", "X10", "X12")]
        assert [(c.hit, c.value) for c in absent] == [(None, None)] * 3


def test_truncated_data_gives_the_same_decided_rows(ctx: CommandContext) -> None:
    """未来函数检查：数据截到 T 重算，T 时已决的行逐位相同。"""
    cut = w.T0 + 90 * DAY_MS
    full = _build(ctx, w.T0 + 200 * DAY_MS)
    short = _build(ctx, cut)
    frozen = [
        row if row.decided_ms is not None and row.decided_ms <= cut
        else replace(row, is_pivot=None, decided_ms=None)
        for row in full if row.bar_ms + STEP <= cut
    ]  # fmt: skip
    assert list(short) == frozen


def test_weekly_stats_cover_every_monday_and_every_combo(ctx: CommandContext) -> None:
    to_ms = w.T0 + 120 * DAY_MS
    rows = (*_build(ctx, to_ms), *_build(ctx, to_ms, "low"))
    store = open_store(ctx.settings.db_url)
    bars = ResearchReader(store.series, "BTC").bars("binance", "perp", "4h", w.T0, to_ms)
    pivots = [
        ConfirmedPivot(p.kind, p.price, p.extreme_ms, p.confirmed_ms)
        for p in store.events.pivots("small", 0, to_ms)
    ]
    store.close()
    stats = weekly_stats(rows, bars, pivots, RULES, w.T0, to_ms)
    weeks = sorted({s.week_ms for s in stats})
    assert weeks[0] > w.T0
    assert weeks[-1] <= to_ms
    assert all(b - a == TF_MS["1w"] for a, b in pairwise(weeks))
    assert len(stats) == len(weeks) * 2 * 120
    assert all(s.n == 0 for s in stats if "X5" in s.combo_id.split("+"))


def _note(out: Path) -> PanelFileMeta:
    return parse_panel_meta(out.with_name(panel_meta_name(out.name)).read_text(encoding="utf-8"))


def test_combo_export_is_marked_when_it_crosses_the_dev_end(
    ctx: CommandContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """统计的截止时刻晚于登记的终点，说明文件里就要看得出来。"""
    out = ctx.settings.data_dir / "combos.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    run_pivots_init(ctx, PivotsInitArgs(w.PANEL_ID, out))
    last = _note(out).last_ms
    assert last is not None
    for i, (dev_end, past) in enumerate(((last, False), (last - 1, True)), start=1):
        rules = study_rules().model_copy(update={"dev_end_ms": dev_end})
        monkeypatch.setattr("research.study.pivots.study_rules", lambda rules=rules: rules)
        later = replace(ctx, clock=FixedClock(ctx.clock.now_ms() + i))  # 运行编号带时刻，不能重
        run_pivots_init(later, PivotsInitArgs(w.PANEL_ID, out))
        assert (_note(out).dev_end_ms, _note(out).past_dev_end) == (dev_end, past)


def test_command_writes_every_stat_and_never_reads_the_holdout(ctx: CommandContext) -> None:
    out = ctx.settings.data_dir / "combos.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    assert run_pivots_init(ctx, PivotsInitArgs(w.PANEL_ID, out)) == 0
    lines = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert {line["kind"] for line in lines} == {"high", "low"}
    assert max(line["week_ms"] for line in lines) <= SPLIT.dev_to_ms
    note = _note(out)
    assert (note.rows, note.dev_end_ms, note.past_dev_end) == (
        len(lines), study_rules().dev_end_ms, False,
    )  # fmt: skip
    (report,) = w.reports(ctx, "pivots")
    assert report["in_sample"] is True
    assert report["run"]["holdout_unsealed"] is False
    assert report["head"]["holdout_opens"] == 0
    assert report["head"]["n_hypotheses"] == len(lines) == report["stats"]["rows"]
    for kind in ("high", "low"):
        side = report["kinds"][kind]
        assert side["rows"] == (
            side["hits"] + side["misses"] + side["undecided"] + side["confirmed_on_close"]
        )
        assert 0 < side["base_rate_rows"] < 1
        assert set(side["models"]) == {"M1", "M2", "M3", "M4"}
        assert side["conditions"]["X5"]["known"] == 0


def test_holdout_contents_do_not_change_the_result(world: Path, tmp_path: Path) -> None:
    """留出集里的行情全换成假数据，输出一个字节都不变。"""
    outs = []
    for name in ("a", "b"):
        ctx = w.context(world, tmp_path / name)
        if name == "b":
            store = open_store(ctx.settings.db_url)
            fake = w.tampered(w.market(), SPLIT.holdout_from_ms)
            store.series.upsert_bars("binance", "perp", "BTC", "15m", fake)
            hourly = aggregate(fake, "1h", fake[-1].close_ms)
            store.series.upsert_bars("binance", "perp", "BTC", "1h", hourly)
            store.close()
        out = tmp_path / name / "combos.jsonl"
        run_pivots_init(ctx, PivotsInitArgs(w.PANEL_ID, out))
        outs.append(out.read_bytes())
    assert outs[0] == outs[1]


def test_without_replayed_pivots_the_command_refuses(tmp_path: Path) -> None:
    bars = w.market()
    source = w.build_file(tmp_path / "s.db", bars, w.panel(bars))
    ctx = w.context(source, tmp_path / "run")
    with pytest.raises(StudyError, match="import p2"):
        run_pivots_init(ctx, PivotsInitArgs(w.PANEL_ID, tmp_path / "x.jsonl"))
    with pytest.raises(StudyError, match="面板不存在"):
        run_pivots_init(ctx, PivotsInitArgs("nope", tmp_path / "x.jsonl"))
    assert not (tmp_path / "x.jsonl").exists()
