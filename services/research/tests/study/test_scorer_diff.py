"""`python -m research.scorer_diff`：同一格逐值比对，回灌带来的差异单列。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from quant.factors.panel import PanelRow
from quant.factors.spec import FactorValue, Reason, load_factor_set, load_factor_set_version
from quant.scorer.model import load_scorer
from quant.series import DAY_MS, HOUR_MS
from research.commands import CommandContext
from research.errors import StudyError
from research.scorer_diff import DiffArgs, compare_scores, main, run_scorer_diff, seed_effects
from research.storage.engine import open_store
from research.storage.panels import PanelMeta
from research.study._scoring import project_rows, score_panel

from . import fit_world as f
from . import study_world as w
from .synthetic import STEP, T0

V1, V2 = load_factor_set(), load_factor_set_version("factors-v2")
OLD, NEW = load_scorer("scorer_v0_1", V1), load_scorer("scorer_v0_2", V2)
LIVE = "live-BTC-factors-v1"
SEEDED = "E_btc_qqq"


def _value(factor_id: str, ts_ms: int, raw: float | None, norm: float | None) -> FactorValue:
    missing: Reason = "no_data" if raw is None else "short_baseline"
    return FactorValue(factor_id, 1, ts_ms, ts_ms % STEP == 0, raw, None, norm, 1.0, 0, 0.0,
                       None if norm is not None else missing, ts_ms)  # fmt: skip


def _live_row(ts_ms: int, raw: float | None) -> PanelRow:
    """线上的一格：计分因子都有值，只有 `E_btc_qqq` 基线不够。"""
    cats = {"P_oi_px_quadrant": "open_long", "S_va_pos": "above"}
    values = []
    for spec in V1.factors:
        if spec.id in cats:
            base = _value(spec.id, ts_ms, None, None)
            values.append(replace(base, cat=cats[spec.id], reason=None))
        elif spec.id == SEEDED:
            values.append(_value(spec.id, ts_ms, raw, None))
        else:
            values.append(_value(spec.id, ts_ms, 1.0, 0.2))
    return PanelRow("BTC", ts_ms, ts_ms % STEP == 0, "factors-v1", tuple(values))


def _seeds(cells: int, end_ms: int) -> list[FactorValue]:
    return [
        _value(SEEDED, end_ms - i * STEP, float(i % 11), 0.0) for i in range(cells, 0, -1)
    ]  # fmt: skip


# ---------------------------------------------------------------- 同一格数据
def test_identical_weights_score_identically_on_the_same_rows() -> None:
    rows = [_live_row(T0 + i * STEP, 1.0) for i in range(20)]
    old = score_panel(project_rows(rows, V1), OLD, V1)
    new = score_panel(project_rows(rows, V2), NEW, V2)
    assert compare_scores(old, new) == []
    nudged = (replace(new[0], coverage=0.5), *new[1:])
    assert compare_scores(old, nudged) == [(T0, old[0].score, new[0].score)], "覆盖率不同也算"
    with pytest.raises(ValueError, match="同一批格"):
        compare_scores(old, new[1:])


def test_projection_drops_values_of_another_factor_version() -> None:
    """同名因子改过定义（version 加 1）就不是同一个数，不能拿去给绑定旧定义的规则打分。"""
    row = _live_row(T0, 1.0)
    first, *rest = row.values
    bumped = replace(row, values=(replace(first, version=first.version + 1), *rest))
    (kept,) = project_rows([bumped], V1)
    assert [v.factor_id for v in kept.values] == [v.factor_id for v in rest]


# ---------------------------------------------------------------- 回灌
def test_seeding_gives_the_factor_a_norm_and_moves_only_that_input() -> None:
    row = _live_row(T0 + HOUR_MS, 10.0)
    need = V2.by_id()[SEEDED].norm.required_n
    (effect,) = seed_effects([row], {SEEDED: _seeds(need, T0 + STEP)}, NEW, V2)
    assert set(effect.norms) == {SEEDED}
    assert effect.norms[SEEDED] > 0
    assert effect.coverage_after == pytest.approx(effect.coverage_before + 0.04)
    assert effect.after != effect.before
    short = _seeds(need - 2, T0 + STEP)
    (nothing,) = seed_effects([row], {SEEDED: short}, NEW, V2)
    assert (nothing.norms, nothing.after) == ({}, nothing.before), "差一个样本也不给"


def test_baseline_never_looks_past_the_cell_and_prefers_live_values() -> None:
    need = V2.by_id()[SEEDED].norm.required_n
    seeds = _seeds(need, T0)
    rows = [_live_row(T0, 3.0), _live_row(T0 + HOUR_MS, 5.0), _live_row(T0 + STEP, 5.0)]
    before = seed_effects(rows, {SEEDED: seeds}, NEW, V2)
    later = [*seeds, *(_value(SEEDED, T0 + i * STEP, 1e9, 0.0) for i in range(1, 5))]
    after = seed_effects(rows, {SEEDED: later}, NEW, V2)
    assert before == after, "t 及以后的长历史格不许进基线"
    clash = [*seeds, _value(SEEDED, T0, 1e9, 0.0)]
    assert seed_effects(rows, {SEEDED: clash}, NEW, V2) == before, "同一格以线上记下的为准"


def test_baseline_only_reaches_back_one_window() -> None:
    norm = V2.by_id()[SEEDED].norm
    assert norm.window_d is not None
    row, ancient = _live_row(T0, 10.0), T0 - norm.window_d * DAY_MS
    (effect,) = seed_effects([row], {SEEDED: _seeds(norm.required_n + 50, ancient)}, NEW, V2)
    assert (effect.norms, effect.before == effect.after) == ({}, True), "窗口之外的样本不算数"


def test_missing_readings_stay_missing() -> None:
    (effect,) = seed_effects([_live_row(T0, None)], {SEEDED: _seeds(400, T0)}, NEW, V2)
    assert (effect.norms, effect.before == effect.after) == ({}, True)


# ---------------------------------------------------------------- 命令
def test_run_reports_both_parts_and_registers_a_sealed_run(fit_ctx: CommandContext) -> None:
    store = open_store(fit_ctx.settings.db_url)
    end = f.END + 10 * STEP
    store.panels.save_meta(PanelMeta(LIVE, "BTC", "live", "factors-v1", "live", f.END, end, end))
    store.panels.save_rows(LIVE, [_live_row(f.END + STEP * i, 1.0) for i in range(1, 11)])
    store.close()
    body = run_scorer_diff(fit_ctx, DiffArgs(f.PANEL_ID, "scorer_v0_1", "scorer_v0_2", LIVE))
    assert body["same_cells"]["identical"]
    assert body["same_cells"]["cells"] == (f.SPLIT.dev_to_ms - f.T0) // STEP + 1
    seeded = body["seed_effect"]
    assert set(seeded["seeded_factors"]) == {
        "E_btc_qqq", "P_oi_chg_4h", "P_oi_chg_24h", "P_oi_to_vol", "P_ls_acct",
    }  # fmt: skip
    assert seeded["weights"] == {"E_btc_qqq": 4}, "其余几个不计分，回灌不影响分数"
    assert (seeded["cells"], seeded["cells_changed"]) == (10, 0), "这份面板里它没有长历史"
    (report,) = w.reports(fit_ctx, "diff")
    assert not report["run"]["holdout_unsealed"]


def test_swapped_panels_and_unknown_versions_are_refused(fit_ctx: CommandContext) -> None:
    with pytest.raises(StudyError, match="线上导入的面板"):
        run_scorer_diff(
            fit_ctx, DiffArgs(f.PANEL_ID, "scorer_v0_1", "scorer_v0_2", f.PANEL_ID)
        )  # fmt: skip
    with pytest.raises(StudyError, match="scorer_v9_9 用不了"):
        run_scorer_diff(fit_ctx, DiffArgs(f.PANEL_ID, "scorer_v0_1", "scorer_v9_9"))
    with pytest.raises(StudyError, match="面板不存在"):
        run_scorer_diff(fit_ctx, DiffArgs(f.PANEL_ID, "scorer_v0_1", "scorer_v0_2", LIVE))
    assert not fit_ctx.settings.runs_dir.exists(), "没登记过运行"


def test_command_fails_when_the_versions_disagree(
    fit_ctx: CommandContext, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("RESEARCH_DB_URL", fit_ctx.settings.db_url)
    monkeypatch.setenv("RESEARCH_DATA_DIR", str(tmp_path / "out"))
    assert main(["--panel", f.PANEL_ID]) == 0
    monkeypatch.setattr("research.scorer_diff.compare_scores", lambda a, b: [(1, 2, 3)])
    assert main(["--panel", f.PANEL_ID]) == 1
