"""`fit scorer`：走真实研究库，验证流程的每个承诺——真信号有分、噪声 0 分、留出集不动。"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from quant.scorer.model import load_scorer
from quant.series import DAY_MS, OFFICIAL_STEP_MS
from research.cli import main
from research.commands import CommandContext, FitScorerArgs
from research.errors import StudyError
from research.storage.engine import open_store
from research.study._fit_rules import fit_rules
from research.study.fit import run_fit_scorer
from research.study.splits import walk_forward

from . import fit_world as f
from . import study_world as w
from .conftest import NOW

ARGS = FitScorerArgs(f.PANEL_ID, f.VERSION)


@pytest.fixture(scope="module")
def report(fitted: CommandContext) -> dict[str, Any]:
    (found,) = w.reports(fitted, "fit")
    return found


def _by_factor(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["factor_id"]: row for row in report["factors"]}


# ---------------------------------------------------------------- 产物
def test_planted_signals_get_all_the_points_and_everything_else_gets_zero(
    report: dict[str, Any],
) -> None:
    rows = _by_factor(report)
    assert tuple(rows) == f.CORE
    assert set(report["passed"]) == set(f.SIGNALS)
    assert {k for k, row in rows.items() if row["weight"] > 0} == set(f.SIGNALS)
    assert sum(row["weight"] for row in rows.values()) == 80
    assert all(rows[k]["sign"] == f.direction(k) for k in f.SIGNALS)
    assert set(report["watchlist"]) == set(f.CORE) - set(f.SIGNALS)
    assert all(rows[k]["reasons"] for k in report["watchlist"])


def test_a_strong_factor_against_its_prior_gets_nothing(report: dict[str, Any]) -> None:
    row = _by_factor(report)[f.BACKWARDS]
    main_window = next(item for item in row["windows"] if item["window_h"] == 24)
    assert abs(main_window["t_adj"]) > 5
    assert row["weight"] == 0
    assert row["reasons"] == ["实测方向为负，与先验方向相反"]


def test_the_rule_file_loads_like_an_online_one_and_claims_nothing(
    fitted: CommandContext, new_scorer: Path, report: dict[str, Any]
) -> None:
    loaded = load_scorer(f.VERSION, f.FACTORS, rules_dir=new_scorer.parent)
    rules, origin = loaded.rules, loaded.rules.provenance
    assert report["outcome"]["produced"]
    assert report["outcome"]["config_hash"] == loaded.config_hash
    assert (rules.scorer_version, rules.status) == (f.VERSION, "experimental")
    assert origin is not None
    assert (origin.holdout.checked, origin.holdout.ic) == (False, None)
    assert origin.run_id == report["run"]["run_id"] == new_scorer.parent.name
    assert (origin.train_from_ms, origin.train_to_ms) == (f.T0, f.SPLIT.dev_to_ms)
    assert origin.n_bars == report["head"]["n_bars"]
    assert origin.n_eff == origin.n_bars // 6
    assert origin.hypotheses_tested == report["head"]["n_hypotheses"] == 3 * len(f.CORE)
    base = load_scorer("scorer_v0_1", f.FACTORS).rules
    assert [w for w in rules.weights if w.layer == "satellite"] == [
        w for w in base.weights if w.layer == "satellite"
    ]


def test_caps_hold_in_the_rule_file(new_scorer: Path) -> None:
    rules = load_scorer(f.VERSION, f.FACTORS, rules_dir=new_scorer.parent).rules
    family: defaultdict[str, int] = defaultdict(int)
    for item in rules.weights:
        family[f.SPECS[item.factor].family] += item.weight
        assert item.weight <= rules.caps.single
    assert max(family.values()) <= rules.caps.family
    assert sum(family.values()) == 100


def test_the_rule_file_discloses_how_it_was_made(new_scorer: Path) -> None:
    notes = load_scorer(f.VERSION, f.FACTORS, rules_dir=new_scorer.parent).rules.notes.base
    assert notes[0].startswith("权重由 2022-01-01 至 2024-01-")
    assert f"检验了 {3 * len(f.CORE)} 个假设" in notes[0]
    assert "没有经过回测" in notes[1]
    assert any("不足以覆盖完整牛熊" in line for line in notes)
    assert "先验权重" not in "".join(notes)


def test_bands_come_from_the_training_distribution(report: dict[str, Any]) -> None:
    bands = report["outcome"]["bands"]
    assert (bands[0]["min_score"], bands[-1]["max_score"]) == (-100, 100)
    dev = report["in_sample"]["new"]
    shares = [band["n"] / dev["n"] for band in dev["bands"]]
    # 分数是整数，这里一个整数分约占 3% 的格子；边界上的分归外侧那一档，中性档因此最多少两份。
    assert shares == pytest.approx([0.1, 0.2, 0.4, 0.2, 0.1], abs=0.08)


# ---------------------------------------------------------------- 报告
def test_the_report_shows_every_number_behind_each_decision(report: dict[str, Any]) -> None:
    folds = walk_forward(f.SPLIT.dev_from_ms, f.SPLIT.dev_to_ms)
    for row in report["factors"]:
        assert [item["window_h"] for item in row["windows"]] == [4, 24, 72]
        assert len(row["folds"]) == len(folds) >= 3
        assert all(fold["n"] > 0 and fold["n_eff"] > 0 for fold in row["folds"])
        assert all(item["q_value"] is not None for item in row["windows"])
    assert [c["name"] for c in report["controls"]] == ["icir", "equal", "ridge", "prior"]
    assert all(c["ic"] > 0.1 and c["n_eff"] > 0 for c in report["controls"])
    assert {role: item["segment"] for role, item in report["in_sample"].items()} == {
        "new": "dev", "base": "dev",
    }  # fmt: skip
    assert report["head"]["n_bars"] == (f.SPLIT.dev_to_ms - f.T0) // OFFICIAL_STEP_MS + 1
    assert report["head"]["lines"][1] == "留出集已查看：本份数据 0 次 / 全部数据 0 次。"


def test_the_report_names_its_weak_points(report: dict[str, Any]) -> None:
    fragile = report["fragile"]
    assert "看过一部分开发区结果之后" in fragile["sentences"][0]
    assert [row["factor_id"] for row in fragile["winners"]] == report["passed"]
    assert {row["factor_id"] for row in fragile["failed_fdr"]} == set(report["passed_without_fdr"])
    assert fragile["promoted_winners"] == [], "第 1 版面板没有升级过的因子"
    listed = {row["factor_id"] for row in fragile["borderline"] + fragile["failed_fdr"]}
    assert all(any(name in line for line in fragile["sentences"]) for name in listed)


def test_nothing_after_the_holdout_boundary_can_change_the_result(
    fitted: CommandContext, new_scorer: Path, fake_db: Path, tmp_path: Path
) -> None:
    """把留出集的行情与面板全换成极端假数据，报告与规则文件必须逐字节不变。"""
    other = w.context(fake_db, tmp_path, NOW)
    run_fit_scorer(other, ARGS)
    folder = other.settings.runs_dir / new_scorer.parent.name
    for name in ("report.json", new_scorer.name):
        assert (folder / name).read_bytes() == (new_scorer.parent / name).read_bytes()


def test_the_run_is_registered_without_opening_the_holdout(
    fitted: CommandContext, report: dict[str, Any]
) -> None:
    store = open_store(fitted.settings.db_url)
    record = store.runs.get(report["run"]["run_id"])
    opens = store.runs.holdout_opens()
    store.close()
    assert opens == 0
    assert record is not None
    assert (record.kind, record.holdout_unsealed) == ("fit", False)
    assert record.finished_ms is not None
    assert record.n_hypotheses == 3 * len(f.CORE)
    assert json.loads(record.params_json)["scorer_version"] == f.VERSION


# ---------------------------------------------------------------- 没有结论与拒绝
def test_pure_noise_produces_a_report_but_no_version(tmp_path: Path) -> None:
    bars = f.market()
    source = f.build_file(tmp_path / "noise.db", bars, f.panel(bars, strength=0.0))
    ctx = w.context(source, tmp_path / "run", NOW)
    with pytest.raises(StudyError, match="没有产出新版本"):
        run_fit_scorer(ctx, ARGS)
    (report,) = w.reports(ctx, "fit")
    assert report["outcome"]["produced"] is False
    assert (
        "凑不满 80" in report["outcome"]["reason"] or "没有因子入选" in report["outcome"]["reason"]
    )
    assert all(row["weight"] == 0 for row in report["factors"])
    assert list(ctx.settings.runs_dir.glob("*/scorer_*.json")) == []
    store = open_store(ctx.settings.db_url)
    record = store.runs.get(report["run"]["run_id"])
    store.close()
    assert record is not None
    assert record.finished_ms is not None


def test_bad_requests_are_refused_before_anything_is_registered(fit_ctx: CommandContext) -> None:
    store = open_store(fit_ctx.settings.db_url)
    meta = store.panels.meta(f.PANEL_ID)
    assert meta is not None
    store.panels.save_meta(replace(meta, panel_id="old", factor_set_version="factors-v0"))
    store.panels.save_meta(replace(meta, panel_id="short", to_ms=f.T0 + 900 * DAY_MS))
    store.close()
    for panel_id, version, message in (
        ("nope", f.VERSION, "面板不存在"),
        ("old", f.VERSION, "请重建面板"),
        ("short", f.VERSION, "少于要求的 730 天"),
        (f.PANEL_ID, "v1", "版本名不合法"),
        (f.PANEL_ID, "../scorer_v1_0", "版本名不合法"),
        (f.PANEL_ID, "scorer_v0_1", "已存在"),
    ):
        with pytest.raises(StudyError, match=message):
            run_fit_scorer(fit_ctx, FitScorerArgs(panel_id, version))
    assert not fit_ctx.settings.runs_dir.exists()


def test_an_unknown_base_version_is_a_study_error(
    fit_ctx: CommandContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = fit_rules().model_copy(update={"base_scorer": "scorer_v8_8"})
    monkeypatch.setattr("research.study.fit.fit_rules", lambda: broken)
    with pytest.raises(StudyError, match="底稿 scorer_v8_8 用不了"):
        run_fit_scorer(fit_ctx, ARGS)
    assert not fit_ctx.settings.runs_dir.exists()


def test_a_panel_without_rows_is_reported(fit_ctx: CommandContext) -> None:
    store = open_store(fit_ctx.settings.db_url)
    meta = store.panels.meta(f.PANEL_ID)
    assert meta is not None
    store.panels.save_meta(replace(meta, panel_id="empty"))
    store.close()
    with pytest.raises(StudyError, match="没有数据"):
        run_fit_scorer(fit_ctx, FitScorerArgs("empty", f.VERSION))


def test_command_line_entry(fit_ctx: CommandContext, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RESEARCH_DB_URL", fit_ctx.settings.db_url)
    monkeypatch.setenv("RESEARCH_DATA_DIR", str(fit_ctx.settings.data_dir))
    assert main(["fit", "scorer", "--panel", f.PANEL_ID, "--version", f.VERSION]) == 0
    assert len(list(fit_ctx.settings.runs_dir.glob(f"fit-*/{f.VERSION}.json"))) == 1
    assert main(["fit", "scorer", "--panel", "nope", "--version", f.VERSION]) == 1
