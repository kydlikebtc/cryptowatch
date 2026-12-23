"""`study factors`：走真实研究库，检出真信号、不碰留出集、开封必登记。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from quant.factors.panel import PanelRow
from quant.series import HOUR_MS
from research.cli import main
from research.commands import CommandContext, StudyFactorsArgs
from research.errors import StudyError
from research.storage.engine import open_store
from research.study.factors import run_study_factors
from research.study.splits import split_holdout

from . import study_world as w
from .synthetic import STEP

SPLIT = split_holdout(w.T0, w.END)
WINDOWS = (4, 24)
SEALED = StudyFactorsArgs(w.PANEL_ID, WINDOWS, unseal_holdout=False)
OPENED = StudyFactorsArgs(w.PANEL_ID, WINDOWS, unseal_holdout=True)


@pytest.fixture(scope="module")
def seeded(tmp_path_factory: pytest.TempPathFactory) -> Path:
    bars = w.market()
    return w.build_file(tmp_path_factory.mktemp("study") / "s.db", bars, w.panel(bars))


@pytest.fixture
def ctx(seeded: Path, tmp_path: Path) -> CommandContext:
    return w.context(seeded, tmp_path)


def _studies(report: dict[str, Any], segment: str) -> dict[tuple[str, int], dict[str, Any]]:
    rows = report["segments"][segment]["studies"]
    return {(row["factor_id"], row["window_h"]): row for row in rows}


def test_sealed_run_finds_planted_signals_and_states_the_number_of_hypotheses(
    ctx: CommandContext,
) -> None:
    assert run_study_factors(ctx, SEALED) == 0
    (report,) = w.reports(ctx, "factors")
    head, dev = report["head"], report["segments"]["dev"]
    k = 2 * (3 + len(w.NOISE)) + 1  # 稀疏因子只在 4 小时窗口上够样本
    assert head["n_hypotheses"] == dev["n_hypotheses"] == k
    assert head["lines"][0] == f"本次检验了 {k} 个假设，按 5% 显著性预期约 1.15 个假阳性。"
    assert head["lines"][1] == "留出集已查看：本份数据 0 次 / 全部数据 0 次。"
    assert head["span_ms"] == [SPLIT.dev_from_ms, SPLIT.dev_to_ms]
    assert head["n_bars"] == (SPLIT.dev_to_ms - SPLIT.dev_from_ms) // STEP + 1
    assert head["n_eff"] == head["n_bars"] // 6
    assert "不足以覆盖完整牛熊" in head["market_note"]
    studies = _studies(report, "dev")
    assert studies[w.UP, 4]["fdr_pass"]
    assert studies[w.UP, 4]["ic"] > 0.1
    assert studies[w.UP, 4]["q_value"] <= 0.1
    assert studies[w.DOWN, 4]["fdr_pass"]
    assert studies[w.DOWN, 4]["ic"] < -0.1
    assert sum(studies[name, h]["fdr_pass"] for name in w.NOISE for h in WINDOWS) <= 1
    assert dev["clusters"] == [[w.UP, w.TWIN]]
    assert list(report["segments"]) == ["dev"]
    assert report["holdout"]["checks"] is None


def test_every_study_row_carries_sample_sizes(ctx: CommandContext) -> None:
    run_study_factors(ctx, SEALED)
    (report,) = w.reports(ctx, "factors")
    dev = report["segments"]["dev"]
    row = _studies(report, "dev")[w.UP, 24]
    assert row["n"] == report["head"]["n_bars"]
    assert row["n_eff"] == pytest.approx(row["n"] / 6)
    assert row["min_detectable_ic"] == pytest.approx(1.96 / row["n_eff"] ** 0.5)
    assert row["n_months"] == 11
    assert [cut["cut"] for cut in row["by_year"]] == ["year:2023"]
    assert sum(cut["n"] for cut in row["by_regime"]) == row["n"]
    assert all(point["n_eff"] > 0 for c in dev["ic_decay"] for point in c["curve"] if point["n"])
    assert all(pair["n"] >= 180 for pair in dev["correlations"])
    why = {(x["factor_id"], x["window_h"]): x["reason"] for x in dev["not_tested"]}
    assert "低于 30" in why[w.SPARSE, 24]
    assert "没有同时具备" in why[w.NUMERIC[-1], 4]
    category = next(spec.id for spec in w.FACTORS.factors if spec.categories)
    assert "类别因子" in why[category, None]
    coverage = {row["factor_id"]: row for row in dev["coverage"]}
    assert coverage[w.SPARSE]["usable"] == 60
    assert coverage[w.SPARSE]["missing"] == {"no_data": report["head"]["n_bars"] - 60}


def test_sealed_report_does_not_depend_on_holdout_data(ctx: CommandContext, tmp_path: Path) -> None:
    """把留出集的行情与面板全换成极端假数据，未开封的报告必须一字不差。"""
    run_study_factors(ctx, SEALED)
    bars = w.market()
    rows = [_flip(row) if row.ts_ms >= SPLIT.holdout_from_ms else row for row in w.panel(bars)]
    fake = w.build_file(tmp_path / "fake.db", w.tampered(bars, SPLIT.holdout_from_ms), rows)
    other = w.context(fake, tmp_path / "other")
    run_study_factors(other, SEALED)
    assert w.reports(other, "factors") == w.reports(ctx, "factors")


def _flip(row: PanelRow) -> PanelRow:
    extreme = (replace(v, raw=1.0, norm=1.0, reason=None) for v in row.values)
    return replace(row, values=tuple(extreme))


def test_unsealing_is_counted_and_checks_the_sign(ctx: CommandContext) -> None:
    run_study_factors(ctx, OPENED)
    run_study_factors(w.later(ctx), OPENED)
    run_study_factors(w.later(ctx, 2000), SEALED)
    first, second, third = w.reports(ctx, "factors")
    lines = [report["head"]["lines"][1] for report in (first, second, third)]
    assert lines == [f"留出集已查看：本份数据 {n} 次 / 全部数据 {n} 次。" for n in (1, 2, 2)]
    assert first["head"]["span_ms"] == [w.T0, w.END]
    tested = [first["segments"][name]["n_hypotheses"] for name in ("dev", "holdout")]
    assert first["head"]["n_hypotheses"] == sum(tested)
    checks = {(c["factor_id"], c["window_h"]): c for c in first["holdout"]["checks"]}
    assert checks[w.UP, 4]["same_sign"]
    assert checks[w.DOWN, 4]["same_sign"]
    assert checks[w.UP, 4]["holdout_n"] == (w.END - SPLIT.holdout_from_ms) // STEP + 1
    store = open_store(ctx.settings.db_url)
    assert store.runs.holdout_opens(w.DATA_HASH) == 2
    store.close()


def test_a_failed_unsealed_run_still_counts(ctx: CommandContext) -> None:
    store = open_store(ctx.settings.db_url)
    broken = store.panels.meta(w.PANEL_ID)
    assert broken is not None
    store.panels.save_meta(replace(broken, panel_id="empty"))
    store.close()
    with pytest.raises(StudyError, match="没有数据"):
        run_study_factors(ctx, StudyFactorsArgs("empty", WINDOWS, unseal_holdout=True))
    store = open_store(ctx.settings.db_url)
    assert store.runs.holdout_opens() == 1
    store.close()


def test_two_runs_give_identical_results(ctx: CommandContext) -> None:
    run_study_factors(ctx, SEALED)
    run_study_factors(w.later(ctx), SEALED)
    first, second = w.reports(ctx, "factors")
    assert first["segments"] == second["segments"]
    assert first["head"] == second["head"]


def test_bad_requests_are_refused_before_anything_is_registered(ctx: CommandContext) -> None:
    store = open_store(ctx.settings.db_url)
    meta = store.panels.meta(w.PANEL_ID)
    assert meta is not None
    store.panels.save_meta(replace(meta, panel_id="old", factor_set_version="factors-v0"))
    store.panels.save_meta(replace(meta, panel_id="short", to_ms=w.T0 + 72 * HOUR_MS))
    store.close()
    for panel_id, windows, message in (
        ("nope", (24,), "面板不存在"),
        ("old", (24,), "请重建面板"),
        ("short", (24,), "开发区为空"),
        (w.PANEL_ID, (1, 24), "4 小时的整数倍"),
        (w.PANEL_ID, (), "4 小时的整数倍"),
    ):
        with pytest.raises(StudyError, match=message):
            run_study_factors(ctx, StudyFactorsArgs(panel_id, windows, unseal_holdout=True))
    assert not ctx.settings.runs_dir.exists()


def test_command_line_entry(ctx: CommandContext, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RESEARCH_DB_URL", ctx.settings.db_url)
    monkeypatch.setenv("RESEARCH_DATA_DIR", str(ctx.settings.data_dir))
    assert main(["study", "factors", "--panel", w.PANEL_ID, "--windows", "4"]) == 0
    assert len(w.reports(ctx, "factors")) == 1
    assert main(["study", "factors", "--panel", "nope"]) == 1
