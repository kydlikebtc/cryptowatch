"""`eval scorer`：未开封只看开发区；开封要登记，结果写进副本，原文件不动。"""

from __future__ import annotations

import json
from dataclasses import replace
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from quant.scorer.model import load_scorer
from research.cli import main
from research.commands import CommandContext, EvalScorerArgs
from research.errors import StudyError
from research.storage.engine import open_store
from research.study._rules_file import read_scorer
from research.study.evaluate import ScorerEvaluation, _checked_copy, run_eval_scorer

from . import fit_world as f
from . import study_world as w
from .conftest import NOW

BASELINE = Path(str(resources.files("quant.rules").joinpath("scorer_v0_1.json")))


def _opens(ctx: CommandContext) -> int:
    store = open_store(ctx.settings.db_url)
    found = store.runs.holdout_opens()
    store.close()
    return found


def _main(version: dict[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = next(row for row in version["windows"] if row["window_h"] == 24)
    return found


def test_sealed_run_shows_the_dev_part_only_and_marks_it_in_sample(
    fit_ctx: CommandContext, new_scorer: Path, fake_db: Path, tmp_path: Path
) -> None:
    args = EvalScorerArgs(f.PANEL_ID, new_scorer, BASELINE, unseal_holdout=False)
    assert run_eval_scorer(fit_ctx, args) == 0
    (report,) = w.reports(fit_ctx, "eval")
    assert list(report["segments"]) == ["dev"]
    assert report["holdout_copy"] is None
    assert _opens(fit_ctx) == 0
    dev = report["segments"]["dev"]
    assert dev["versions"]["candidate"]["in_sample"]
    assert not dev["versions"]["baseline"]["in_sample"]
    assert _main(dev["versions"]["candidate"])["ic"] > 0.1
    assert dev["common"]["candidate"]["n"] == dev["common"]["baseline"]["n"] > 0
    assert report["head"]["n_hypotheses"] == 6
    other = w.context(fake_db, tmp_path / "other", NOW)
    run_eval_scorer(other, args)
    assert w.reports(other, "eval") == [report]


def test_unsealing_is_registered_and_the_result_goes_into_a_copy(
    fit_ctx: CommandContext, new_scorer: Path
) -> None:
    before = new_scorer.read_bytes()
    args = EvalScorerArgs(f.PANEL_ID, new_scorer, None, unseal_holdout=True)
    assert run_eval_scorer(fit_ctx, args) == 0
    (report,) = w.reports(fit_ctx, "eval")
    assert _opens(fit_ctx) == 1
    assert report["head"]["lines"][1] == "留出集已查看：本份数据 1 次 / 全部数据 1 次。"
    assert report["holdout"] == {"unsealed": True, "opens_this_data": 1, "opens_all_data": 1}
    held = report["segments"]["holdout"]
    assert held["from_ms"] >= f.SPLIT.holdout_from_ms
    assert held["common"] is None
    result = held["versions"]["candidate"]
    assert not result["in_sample"]
    assert _main(result)["ic"] > 0.1
    copy = report["holdout_copy"]
    folder = fit_ctx.settings.runs_dir / report["run"]["run_id"]
    loaded = load_scorer(f.VERSION, f.FACTORS, rules_dir=folder)
    assert loaded.config_hash == copy["config_hash"] != copy["evaluated_config_hash"]
    assert loaded.rules.status == "experimental"
    assert loaded.rules.provenance is not None
    holdout = loaded.rules.provenance.holdout
    assert (holdout.checked, holdout.ic) == (True, _main(result)["ic"])
    assert holdout.n_eff == int(_main(result)["n_eff"])
    assert new_scorer.read_bytes() == before


def test_a_version_without_training_has_nothing_to_write_back(fit_ctx: CommandContext) -> None:
    run_eval_scorer(fit_ctx, EvalScorerArgs(f.PANEL_ID, BASELINE, None, unseal_holdout=True))
    (report,) = w.reports(fit_ctx, "eval")
    assert report["holdout_copy"]["written"] is False
    assert "先验版本" in report["holdout_copy"]["reason"]
    assert not report["segments"]["holdout"]["versions"]["candidate"]["in_sample"]


def test_a_holdout_the_version_was_trained_on_is_refused_before_it_is_opened(
    fit_ctx: CommandContext, new_scorer: Path, tmp_path: Path
) -> None:
    raw = json.loads(new_scorer.read_text(encoding="utf-8"))
    raw["provenance"]["train_to_ms"] = f.SPLIT.holdout_from_ms
    seen = tmp_path / "seen" / new_scorer.name
    seen.parent.mkdir()
    seen.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(StudyError, match="两者重叠"):
        run_eval_scorer(fit_ctx, EvalScorerArgs(f.PANEL_ID, seen, None, unseal_holdout=True))
    assert _opens(fit_ctx) == 0
    assert not fit_ctx.settings.runs_dir.exists()


def test_a_holdout_too_short_for_a_t_value_is_not_written_back(
    new_scorer: Path, tmp_path: Path
) -> None:
    raw, _ = read_scorer(new_scorer, f.FACTORS)
    thin = ScorerEvaluation(
        f.VERSION, "x" * 12, "holdout", 24, 90, 15.0, 0.1, None, (), None, None, 0.0
    )
    path = tmp_path / new_scorer.name
    found = _checked_copy(raw, thin, path, f.FACTORS)
    assert (found["written"], "90 格" in found["reason"]) == (False, True)
    assert not path.exists()


def test_a_panel_without_rows_still_counts_as_opened(fit_ctx: CommandContext) -> None:
    store = open_store(fit_ctx.settings.db_url)
    meta = store.panels.meta(f.PANEL_ID)
    assert meta is not None
    store.panels.save_meta(replace(meta, panel_id="empty"))
    store.close()
    with pytest.raises(StudyError, match="没有数据"):
        run_eval_scorer(fit_ctx, EvalScorerArgs("empty", BASELINE, None, unseal_holdout=True))
    assert _opens(fit_ctx) == 1


def test_command_line_entry(fit_ctx: CommandContext, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RESEARCH_DB_URL", fit_ctx.settings.db_url)
    monkeypatch.setenv("RESEARCH_DATA_DIR", str(fit_ctx.settings.data_dir))
    assert main(["eval", "scorer", "--panel", f.PANEL_ID, "--rules", str(BASELINE)]) == 0
    assert len(w.reports(fit_ctx, "eval")) == 1
    assert main(["eval", "scorer", "--panel", f.PANEL_ID, "--rules", "/nope.json"]) == 1
