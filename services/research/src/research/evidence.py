"""`python -m research.evidence`：导出证据文件 `evidence_v1.json`（P4 规格 5.3）。

只用开发区，没有开封参数。每个因子、每版评分在 4 / 24 / 72 小时三个窗口上检验出了什么，连同运行
编号与数据哈希写进一个文件；行情服务读它，把结论放进评分块。同一份内容也留在本次运行的产物目录里。

    python -m research.evidence --panel <面板> --out packages/quant/src/quant/rules/evidence_v1.json
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from common.logging import get_logger
from quant.evidence import (
    DEFAULT_EVIDENCE_FILE,
    EVIDENCE_VERSION,
    Evidence,
    FactorEvidence,
    ScorerEvidence,
)
from quant.factors.panel import PanelRow
from quant.factors.spec import FactorSet, load_factor_set_version
from quant.rules import RulesError, read_rules
from quant.scorer.model import LoadedScorer, load_scorer, parse_scorer, scorer_filename
from research._exchange_io import write_text
from research._standalone import run_standalone
from research.commands import CommandContext
from research.errors import StudyError
from research.reader import ResearchReader
from research.storage.engine import ResearchStore, open_store
from research.storage.panels import PanelMeta
from research.study import _evidence as calc
from research.study._category import category_maps
from research.study._fit_rules import fit_rules
from research.study._head import study_head
from research.study._labels import GridSample, load_grid
from research.study._rules import StudyRules, study_rules
from research.study._scoring import project_rows, score_panel
from research.study._sealed import SealedData, require_panel
from research.study.evaluate import overlaps_training
from research.study.report import finish_run, start_run
from research.study.splits import EMBARGO_H, Fold, Split, split_holdout, walk_forward

__all__ = ["EvidenceArgs", "main", "run_evidence"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class EvidenceArgs:
    """命令参数。

    Attributes:
        panel_id: 面板标识。
        out: 证据文件写到哪里；已有的会被原子地换掉。
        scorer_files: 除规则里登记的几版之外，另外要检验的评分规则文件（例如刚定权产出的那版）。
    """

    panel_id: str
    out: Path
    scorer_files: tuple[Path, ...] = ()


@dataclass(frozen=True, slots=True)
class _Plan:
    """登记之前就定下来的东西。"""

    meta: PanelMeta
    factors: FactorSet
    split: Split
    folds: tuple[Fold, ...]
    scorers: tuple[tuple[LoadedScorer, FactorSet], ...]


@dataclass(frozen=True, slots=True)
class _Found:
    """全部检验；`n_category` 是类别族的假设个数（含不进证据文件的逐类均值差）。"""

    factors: tuple[calc.Tested, ...]
    n_category: int
    scorers: Mapping[str, tuple[calc.Tested, ...]]

    @property
    def n_hypotheses(self) -> int:
        """各族合计的假设个数。"""
        plain = [t for t in self.factors if t.family != calc.CATEGORY_FAMILY]
        tests = (*plain, *(t for group in self.scorers.values() for t in group))
        return self.n_category + sum(test.result.p is not None for test in tests)


def _bound(data: Mapping[str, Any]) -> FactorSet:
    """评分规则绑定的那一版因子集。"""
    return load_factor_set_version(str(data.get("factor_set_version")))


def _load_scorers(args: EvidenceArgs, rules: StudyRules) -> list[tuple[LoadedScorer, FactorSet]]:
    """规则里登记的几版，加上命令行另给的文件；每版用它自己绑定的因子集加载。"""
    found = []
    try:
        for version in rules.evidence.scorers:
            factors = _bound(read_rules(scorer_filename(version)))
            found.append((load_scorer(version, factors), factors))
        for path in args.scorer_files:
            data = read_rules(path.name, path)
            factors = _bound(data)
            found.append((parse_scorer(data, factors, name=path.name), factors))
    except RulesError as exc:
        raise StudyError(f"评分规则用不了: {exc}") from exc
    names = [scorer.rules.scorer_version for scorer, _ in found]
    if len(set(names)) != len(names):
        raise StudyError(f"同一版评分给了两次: {names}")
    return found


def _plan(store: ResearchStore, args: EvidenceArgs, rules: StudyRules) -> _Plan:
    meta, factors = require_panel(store, args.panel_id)
    fit = fit_rules()
    split = split_holdout(meta.from_ms, meta.to_ms, embargo_h=max(EMBARGO_H, *_windows(rules)))
    folds = walk_forward(split.dev_from_ms, split.dev_to_ms, train_months=fit.train_months,
                         test_months=fit.test_months)  # fmt: skip
    return _Plan(meta, factors, split, folds, tuple(_load_scorers(args, rules)))


def _windows(rules: StudyRules) -> tuple[int, ...]:
    return rules.evidence.windows_h


def _measure(
    plan: _Plan, rows: Sequence[PanelRow], grid: GridSample, rules: StudyRules
) -> _Found:  # fmt: skip
    maps, labels = category_maps(plan.factors), grid.labels
    families = calc.factor_series(rows, plan.factors, maps)
    mapped, n_category = calc.mapped_tests(
        families[calc.CATEGORY_FAMILY], rows, labels, plan.factors, maps, plan.folds, rules
    )
    numeric = [
        test
        for name in (calc.CORE_FAMILY, calc.OTHER_FAMILY)
        for test in calc.test_family(name, families[name], labels, plan.folds, rules)
    ]
    scorers = {}
    for scorer, factors in plan.scorers:
        name = scorer.rules.scorer_version
        scores = score_panel(project_rows(rows, factors), scorer, factors)
        series = calc.score_series([(item.ts_ms, item.score) for item in scores])
        scorers[name] = calc.test_family(name, {name: series}, labels, plan.folds, rules)
    return _Found((*numeric, *mapped), n_category, scorers)


def _factor_evidence(plan: _Plan, found: _Found, fdr_q: float) -> dict[str, FactorEvidence]:
    """顺序同因子集；没有长历史的数值因子也列出来（样本不足）；没有分值映射的类别因子不列。"""
    base = next(
        scorer for scorer, factors in plan.scorers
        if factors.factor_set_version == plan.factors.factor_set_version
    )  # fmt: skip
    signs = calc.signs_of(plan.factors, base)
    names = dict.fromkeys(test.name for test in found.factors)
    return {
        factor_id: calc.judge(
            [test for test in found.factors if test.name == factor_id], signs[factor_id], fdr_q
        )
        for factor_id in plan.factors.ids
        if factor_id in names
    }


def _assemble(
    plan: _Plan, found: _Found, run_id: str, span: tuple[int, int], rules: StudyRules
) -> Evidence:
    scorers = {}
    for scorer, _ in plan.scorers:
        name = scorer.rules.scorer_version
        got = calc.judge(found.scorers[name], 1, rules.fdr_q)
        scorers[name] = ScorerEvidence(
            verdict=got.verdict, windows=got.windows, in_sample=overlaps_training(scorer, *span)
        )
    return Evidence(
        evidence_version=EVIDENCE_VERSION, run_id=run_id, data_hash=plan.meta.data_hash,
        from_ms=span[0], to_ms=span[1], dev_end_ms=rules.dev_end_ms,
        factors=_factor_evidence(plan, found, rules.fdr_q), scorers=scorers,
    )  # fmt: skip


def _detail(found: _Found) -> dict[str, Any]:
    """报告里的明细：每个检验的 p 与 q，证据文件里只有结论。"""
    groups = [*found.factors, *(test for group in found.scorers.values() for test in group)]
    sizes = Counter(test.family for test in groups if test.result.p is not None)
    return {
        "families": {**sizes, calc.CATEGORY_FAMILY: found.n_category},
        "tests": [asdict(test) for test in groups],
    }


def _run(ctx: CommandContext, store: ResearchStore, args: EvidenceArgs) -> Evidence:
    rules = study_rules()
    plan = _plan(store, args, rules)
    versions = {s.rules.scorer_version: s.config_hash for s, _ in plan.scorers}
    params = {"panel_id": plan.meta.panel_id, "windows_h": list(_windows(rules)),
              "scorers": versions, "study_rules": rules.rule_version}  # fmt: skip
    run = start_run(ctx, store, "evidence", plan.meta.data_hash, params, unseal_holdout=False)
    data = SealedData(store, ResearchReader(store.series, plan.meta.symbol), plan.split, run)
    start, end = plan.split.dev_from_ms, plan.split.dev_to_ms
    rows = tuple(row for row in data.rows(plan.meta.panel_id, start, end) if row.official)
    if not rows:
        raise StudyError(f"面板 {plan.meta.panel_id} 在 [{start}, {end}] 里没有数据；先续算面板")
    grid = load_grid(data, rules, _windows(rules), start, end)
    found = _measure(plan, rows, grid, rules)
    span = (rows[0].ts_ms, rows[-1].ts_ms)
    evidence = _assemble(plan, found, run.run_id, span, rules)
    head = study_head(
        store, run, span_ms=span, n_bars=len(rows), windows_h=_windows(rules), above=grid.above,
        n_hypotheses=found.n_hypotheses,
    )  # fmt: skip
    text = evidence.model_dump_json(indent=2) + "\n"
    write_text(ctx.settings.runs_dir / run.run_id / DEFAULT_EVIDENCE_FILE, text)
    body = {"rule": rules.evidence.model_dump(mode="json"), "split": asdict(plan.split),
            **_detail(found), "evidence": evidence.model_dump(mode="json")}  # fmt: skip
    finish_run(ctx, store, run, head, body)
    write_text(args.out, text)
    return evidence


def run_evidence(ctx: CommandContext, args: EvidenceArgs) -> Evidence:
    """登记一次运行、检验、写文件，返回写出去的内容。

    Raises:
        StudyError: 面板不存在、评分规则用不了，或样本切不出一折。
        ResearchError: 写盘失败。
    """
    store = open_store(ctx.settings.db_url)
    try:
        evidence = _run(ctx, store, args)
    finally:
        store.close()
    counts = dict(Counter(item.verdict for item in evidence.factors.values()))
    _log.info("evidence_written", out=str(args.out), run_id=evidence.run_id, factors=counts,
              scorers={k: v.verdict for k, v in evidence.scorers.items()})  # fmt: skip
    return evidence


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口；返回退出码。"""
    parser = argparse.ArgumentParser(prog="python -m research.evidence", description="导出证据文件")
    parser.add_argument("--panel", required=True, dest="panel_id", help="面板标识")
    parser.add_argument("--out", required=True, type=Path, help="证据文件的路径")
    parser.add_argument("--scorer-file", action="append", default=[], type=Path,
                        dest="scorer_files", help="另外要检验的评分规则文件，可给多次")  # fmt: skip
    ns = parser.parse_args(argv)
    args = EvidenceArgs(ns.panel_id, ns.out, tuple(ns.scorer_files))
    return run_standalone("evidence", lambda ctx: _done(ctx, args))


def _done(ctx: CommandContext, args: EvidenceArgs) -> None:
    run_evidence(ctx, args)


if __name__ == "__main__":
    sys.exit(main())
