"""`python -m research.evidence`：结论与定权报告一致、只看开发区、写出去的文件线上读得回来。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from quant.evidence import Evidence, load_evidence
from quant.factors.spec import load_factor_set_version
from quant.scorer.model import load_scorer
from research.commands import CommandContext
from research.errors import ResearchError, StudyError
from research.evidence import EvidenceArgs, main, run_evidence
from research.storage.engine import open_store
from research.study._category import category_maps
from research.study._evidence import (
    CATEGORY_FAMILY,
    CORE_FAMILY,
    OTHER_FAMILY,
    factor_series,
    judge,
    signs_of,
)
from research.study._evidence import Tested as Judged
from research.study._evidence import test_family as family_of
from research.study._fit_sample import core_candidates
from research.study._inference import IcTest
from research.study._rules import study_rules
from research.study.splits import walk_forward

from . import fit_world as f
from . import study_world as w
from .conftest import NOW
from .synthetic import STEP, T0, label


@pytest.fixture(scope="module")
def ran(
    fit_db: Path, new_scorer: Path, tmp_path_factory: pytest.TempPathFactory
) -> tuple[CommandContext, Path, Evidence]:
    folder = tmp_path_factory.mktemp("evidence")
    ctx, out = w.context(fit_db, folder, NOW), folder / "evidence_v1.json"
    return ctx, out, run_evidence(ctx, EvidenceArgs(f.PANEL_ID, out, (new_scorer,)))


def _report(ctx: CommandContext) -> dict[str, Any]:
    (found,) = w.reports(ctx, "evidence")
    return found


def test_the_file_reads_back_and_covers_only_the_dev_region(
    ran: tuple[CommandContext, Path, Evidence],
) -> None:
    ctx, out, evidence = ran
    assert load_evidence(out) == evidence
    assert (evidence.from_ms, evidence.to_ms) == (f.T0, f.SPLIT.dev_to_ms)
    assert evidence.dev_end_ms == study_rules().dev_end_ms
    assert evidence.data_hash == f.DATA_HASH
    copy = ctx.settings.runs_dir / evidence.run_id / "evidence_v1.json"
    assert copy.read_bytes() == out.read_bytes()
    store = open_store(ctx.settings.db_url)
    record = store.runs.get(evidence.run_id)
    store.close()
    assert record is not None
    assert (record.kind, record.holdout_unsealed) == ("evidence", False)
    assert record.n_hypotheses == _report(ctx)["head"]["n_hypotheses"] > 0


def test_core_family_agrees_with_the_fit_report(
    ran: tuple[CommandContext, Path, Evidence], fitted: CommandContext
) -> None:
    """A 级数值因子与定权是同一批假设：IC、t、是否过多重检验、24 小时窗口的同号折数都要对上。"""
    (fit,) = w.reports(fitted, "fit")
    evidence = ran[2]
    for row in fit["factors"]:
        mine = {item.window_h: item for item in evidence.factors[row["factor_id"]].windows}
        for theirs in row["windows"]:
            got = mine[theirs["window_h"]]
            assert (got.ic, got.t_adj, got.passed_fdr) == (
                theirs["ic"], theirs["t_adj"], theirs["fdr_pass"],
            )  # fmt: skip
        votes = [fold["ic"] for fold in row["folds"]]
        assert mine[24].folds == len(votes)
        assert mine[24].same_sign_folds == sum(ic * mine[24].ic > 0 for ic in votes)


def test_verdicts_follow_the_planted_truth(ran: tuple[CommandContext, Path, Evidence]) -> None:
    evidence = ran[2]
    assert all(evidence.factors[name].verdict == "supports" for name in f.SIGNALS)
    assert evidence.factors[f.BACKWARDS].verdict == "opposite"
    assert evidence.factors["O_maxpain_pull"].verdict == "insufficient", "没有长历史"
    assert evidence.factors["O_maxpain_pull"].windows == ()
    assert "S_wave_phase" not in evidence.factors, "没有分值映射的类别因子算不出 IC"


def test_scorers_are_judged_one_family_each_and_marked_in_sample(
    ran: tuple[CommandContext, Path, Evidence],
) -> None:
    scorers = ran[2].scorers
    assert set(scorers) == {"scorer_v0_1", "scorer_v0_2", f.VERSION}
    assert scorers["scorer_v0_1"] == scorers["scorer_v0_2"], "权重相同，同一格逐值相同"
    assert [scorers[name].in_sample for name in ("scorer_v0_1", f.VERSION)] == [False, True]
    assert scorers[f.VERSION].verdict == "supports"
    assert _report(ran[0])["families"][f.VERSION] == 3


def test_nothing_after_the_holdout_boundary_can_change_the_file(
    ran: tuple[CommandContext, Path, Evidence], fake_db: Path, new_scorer: Path, tmp_path: Path
) -> None:
    other, out = w.context(fake_db, tmp_path, NOW), tmp_path / "e.json"
    run_evidence(other, EvidenceArgs(f.PANEL_ID, out, (new_scorer,)))
    assert out.read_bytes() == ran[1].read_bytes()


def test_bad_requests_are_refused_before_anything_is_registered(
    fit_ctx: CommandContext, tmp_path: Path
) -> None:
    out = tmp_path / "e.json"
    broken = tmp_path / "scorer_v9_9.json"
    broken.write_text("{}", encoding="utf-8")
    twice = tmp_path / "scorer_v0_1.json"
    raw = load_scorer("scorer_v0_1", f.FACTORS).rules.model_dump(mode="json")
    for item in raw["weights"]:
        if item["cat_map"] is None:
            del item["cat_map"]
    twice.write_text(json.dumps(raw), encoding="utf-8")
    for args, message in (
        (EvidenceArgs("nope", out), "面板不存在"),
        (EvidenceArgs(f.PANEL_ID, out, (broken,)), "评分规则用不了"),
        (EvidenceArgs(f.PANEL_ID, out, (twice,)), "给了两次"),
    ):
        with pytest.raises(StudyError, match=message):
            run_evidence(fit_ctx, args)
    assert not fit_ctx.settings.runs_dir.exists()
    assert not out.exists()


def test_a_failed_write_keeps_the_previous_file(fit_ctx: CommandContext, tmp_path: Path) -> None:
    blocked = tmp_path / "missing" / "e.json"
    with pytest.raises(ResearchError):
        run_evidence(fit_ctx, EvidenceArgs(f.PANEL_ID, blocked))
    assert not blocked.exists()


def test_command_line_entry(
    fit_ctx: CommandContext, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("RESEARCH_DB_URL", fit_ctx.settings.db_url)
    monkeypatch.setenv("RESEARCH_DATA_DIR", str(fit_ctx.settings.data_dir))
    out = tmp_path / "e.json"
    assert main(["--panel", "nope", "--out", str(out)]) == 1
    assert main(["--panel", f.PANEL_ID, "--out", str(out)]) == 0
    assert set(load_evidence(out).scorers) == {"scorer_v0_1", "scorer_v0_2"}


# ---------------------------------------------------------------- 判法的边界
def _tested(ic: float | None, q: float | None, *, window_h: int = 24, folds: int = 18) -> Judged:
    t_adj = None if q is None else 3.0
    return Judged("x", "core", window_h, IcTest(ic, t_adj, q, 100.9), 12, folds, q)


@pytest.mark.parametrize(
    ("tests", "sign", "verdict"),
    [
        ([], 1, "insufficient"),
        ([_tested(0.1, None)], 1, "insufficient"),
        ([_tested(0.1, 0.01, folds=0)], 1, "insufficient"),
        ([_tested(0.1, 0.1)], 1, "supports"),
        ([_tested(0.1, 0.1001)], 1, "not_significant"),
        ([_tested(-0.1, 0.01)], 1, "opposite"),
        ([_tested(-0.1, 0.01)], -1, "supports"),
        ([_tested(-0.1, 0.01)], 0, "supports"),
        ([_tested(0.1, 0.01), _tested(-0.1, 0.02, window_h=72)], 1, "opposite"),
        ([_tested(0.1, 0.01), _tested(-0.1, 0.5, window_h=72)], 1, "supports"),
    ],
)
def test_verdict_table(tests: Sequence[Judged], sign: int, verdict: str) -> None:
    assert judge(tests, sign, 0.1).verdict == verdict


def test_windows_come_out_in_ascending_order_with_whole_counts() -> None:
    got = judge([_tested(0.1, 0.5, window_h=72), _tested(0.1, 0.5, window_h=4)], 1, 0.1)
    assert [item.window_h for item in got.windows] == [4, 72]
    assert got.windows[0].n_eff == 100


def test_signs_prefer_the_scoring_direction_over_the_prior() -> None:
    v2 = load_factor_set_version("factors-v2")
    base = load_scorer("scorer_v0_2", v2)
    flipped = tuple(
        replace_weight if item.factor != "S_ma55_dist" else item.model_copy(update={"sign": -1})
        for item in base.rules.weights
        for replace_weight in (item,)
    )
    rules = base.rules.model_copy(update={"weights": flipped})
    signs = signs_of(v2, replace(base, rules=rules))
    assert signs["S_ma55_dist"] == -1
    assert signs["P_funding_8h"] == -1
    assert signs["P_ls_acct"] == 0


def test_families_split_by_grade_and_type_not_by_result() -> None:
    """分族错了多重检验的分母就错了：A 级数值因子必须与定权候选逐个相同。"""
    v2 = load_factor_set_version("factors-v2")
    families = factor_series((), v2, category_maps(v2))
    assert set(families[CORE_FAMILY]) == {spec.id for spec in core_candidates(v2)}
    assert "P_funding_disp" in families[OTHER_FAMILY], "同口径不成立，留在 B 级"
    assert "P_hl_magnet" in families[OTHER_FAMILY]
    assert set(families[CATEGORY_FAMILY]) == {"P_oi_px_quadrant", "S_va_pos"}
    listed = [name for family in families.values() for name in family]
    assert len(listed) == len(set(listed))


def test_folds_without_enough_pairs_do_not_vote() -> None:
    cells = 24 * 30 * 6
    folds = walk_forward(T0, T0 + cells * STEP)
    labels = {4: {T0 + i * STEP: label(T0 + i * STEP, float(i % 7), 4) for i in range(cells)}}
    inside = [t for t in labels[4] if folds[0].test_from_ms <= t <= folds[0].test_to_ms]
    rules = study_rules()
    for kept, votes in ((rules.min_cut_n, 1), (rules.min_cut_n - 1, 0)):
        series = {t: float(labels[4][t].ret_pct) for t in inside[:kept]}
        (got,) = family_of("core", {"x": series}, labels, folds, rules)
        assert (got.folds, got.same_sign) == (votes, votes)
