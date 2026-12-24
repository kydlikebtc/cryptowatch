"""`python -m research.scorer_diff`：两版评分的对拍（P4 规格 3.3.1）。

分两部分，不混在一起说：

- **同一格数据**：开发区每一格的因子取值原样喂给两版，逐格比分数、分档、覆盖率。权重不变的后继版本
  必须一处都不差；
- **回灌带来的差异**（给了 `--live` 才算）：线上记下的格里，新设为可回灌的因子当时基线不够、没有
  标准化值；用长历史面板当基线重算这几个，再用同一版规则各打一次分。差异来自输入，不是规则。

全程只读因子取值，不读任何一格之后的收益，所以第二部分用到近期的格也不算打开留出集。
"""

from __future__ import annotations

import argparse
import sys
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from typing import Any, Final

from common.logging import get_logger
from quant.factors.panel import PanelRow
from quant.factors.spec import (
    BaselineSample,
    FactorSet,
    FactorSpec,
    FactorValue,
    Origin,
    load_factor_set_version,
)
from quant.norm import normalize
from quant.rules import RulesError, read_rules
from quant.scorer.model import LoadedScorer, load_scorer, scorer_filename
from quant.scorer.score import ScoreResult
from quant.series import DAY_MS
from research._standalone import run_standalone
from research.commands import CommandContext
from research.errors import StudyError
from research.reader import ResearchReader
from research.storage.engine import ResearchStore, open_store
from research.storage.panels import PanelMeta
from research.study._head import study_head
from research.study._scoring import project_rows, score_panel
from research.study._sealed import SealedData, require_panel
from research.study.report import finish_run, start_run
from research.study.splits import EMBARGO_H, split_holdout

__all__ = ["DiffArgs", "SeedEffect", "compare_scores", "main", "run_scorer_diff", "seed_effects"]

_log = get_logger(__name__)
_MAX_LISTED: Final = 50


@dataclass(frozen=True, slots=True)
class DiffArgs:
    """命令参数。

    Attributes:
        panel_id: 长历史面板；第一部分用它的开发区，第二部分用它当基线。
        old / new: 两版评分的版本名（包内规则文件）。
        live_panel_id: 导入研究库的线上面板；None 不做第二部分。
    """

    panel_id: str
    old: str
    new: str
    live_panel_id: str | None = None


@dataclass(frozen=True, slots=True)
class SeedEffect:
    """一格线上数据在回灌前后的差别。

    Attributes:
        norms: 因子 → 回灌后的标准化值（回灌前一律为 None）。
        before / after: 同一版规则的分数；覆盖率不足为 None。
    """

    ts_ms: int
    norms: Mapping[str, float]
    before: int | None
    after: int | None
    coverage_before: float
    coverage_after: float


@dataclass(frozen=True, slots=True)
class _Version:
    scorer: LoadedScorer
    factors: FactorSet

    def score(self, rows: Sequence[PanelRow]) -> tuple[ScoreResult, ...]:
        return score_panel(project_rows(rows, self.factors), self.scorer, self.factors)


def _load(version: str) -> _Version:
    try:
        bound = str(read_rules(scorer_filename(version)).get("factor_set_version"))
        factors = load_factor_set_version(bound)
        return _Version(load_scorer(version, factors), factors)
    except RulesError as exc:
        raise StudyError(f"评分规则 {version} 用不了: {exc}") from exc


def _facts(result: ScoreResult) -> dict[str, Any]:
    """除版本标识之外的全部内容。"""
    fields = asdict(result)
    return {k: v for k, v in fields.items()
            if k not in ("scorer_version", "config_hash", "factor_set_version")}  # fmt: skip


def compare_scores(
    old: Sequence[ScoreResult], new: Sequence[ScoreResult]
) -> list[tuple[int, int | None, int | None]]:
    """逐格比对，返回不同的格（时刻，旧分，新分）；分数相同而覆盖率、贡献等不同的也算不同。

    Raises:
        ValueError: 两边的格对不上。
    """
    if [item.ts_ms for item in old] != [item.ts_ms for item in new]:
        raise ValueError("两边不是同一批格")
    return [
        (a.ts_ms, a.score, b.score) for a, b in zip(old, new, strict=True) if _facts(a) != _facts(b)
    ]


def _baseline(
    spec: FactorSpec, seeds: Sequence[FactorValue], live: Sequence[FactorValue], t_ms: int
) -> list[BaselineSample]:
    """线上回灌之后会读到的基线：正式格的非空读数，同一格以线上的为准。"""
    since = t_ms - (spec.norm.window_d or 0) * DAY_MS
    merged: dict[int, BaselineSample] = {}
    sources: tuple[tuple[Origin, Sequence[FactorValue]], ...] = (("seed", seeds), ("live", live))
    for origin, values in sources:
        for value in values:
            if value.official and value.raw is not None and since < value.ts_ms < t_ms:
                merged[value.ts_ms] = BaselineSample(value.ts_ms, value.raw, origin)
    return [merged[ts_ms] for ts_ms in sorted(merged)]


def _reseeded(
    value: FactorValue, spec: FactorSpec, seeds: Sequence[FactorValue], live: Sequence[FactorValue]
) -> FactorValue:
    if value.raw is None or value.norm is not None:
        return value
    got = normalize(value.raw, value.ts_ms, spec.norm, _baseline(spec, seeds, live, value.ts_ms))
    return replace(value, norm=got.norm, baseline_n=got.baseline_n, seed_share=got.seed_share,
                   reason=got.reason)  # fmt: skip


def seed_effects(
    live: Sequence[PanelRow],
    seeds: Mapping[str, Sequence[FactorValue]],
    version: LoadedScorer,
    factors: FactorSet,
) -> tuple[SeedEffect, ...]:
    """每一格线上数据：把 `seeds` 里的因子用长历史当基线重算，前后各打一次分。

    Args:
        live: 线上记下的格（含小时预览），按时刻升序。
        seeds: 因子 → 它在长历史面板里的取值，按时刻升序。
    """
    specs = factors.by_id()
    columns = {
        name: [value for row in live if (value := row.get(name)) is not None] for name in seeds
    }
    after = tuple(
        replace(row, values=tuple(
            _reseeded(v, specs[v.factor_id], seeds[v.factor_id],
                      columns[v.factor_id][: _upto(columns[v.factor_id], row.ts_ms)])
            if v.factor_id in seeds else v
            for v in row.values
        ))
        for row in live
    )  # fmt: skip
    # 打分只看这一格的内容；把小时预览格也打上正式标记只为一次算完，不落库。
    results = [
        score_panel([replace(row, official=True) for row in project_rows(rows, factors)],
                    version, factors)
        for rows in (live, after)
    ]  # fmt: skip
    return tuple(
        SeedEffect(
            row.ts_ms,
            {name: v.norm for name in seeds
             if (v := row.get(name)) is not None and v.norm is not None},
            a.score, b.score, a.coverage, b.coverage,
        )
        for row, a, b in zip(after, *results, strict=True)
    )  # fmt: skip


def _upto(values: Sequence[FactorValue], t_ms: int) -> int:
    return bisect_right([value.ts_ms for value in values], t_ms)


def _newly_seedable(old: FactorSet, new: FactorSet) -> list[str]:
    before = {spec.id for spec in old.factors if spec.seedable}
    return [spec.id for spec in new.factors if spec.seedable and spec.id not in before]


def _live_panel(store: ResearchStore, args: DiffArgs, source: PanelMeta) -> PanelMeta | None:
    """登记运行之前就把两份面板的种类核对好，给反了不留一条空跑的登记。"""
    if args.live_panel_id is None:
        return None
    meta, _ = require_panel(store, args.live_panel_id)
    if (meta.origin, source.origin) != ("live", "seed"):
        raise StudyError("--live 要给线上导入的面板，--panel 要给长历史面板")
    return meta


def _seed_part(
    store: ResearchStore, source: PanelMeta, meta: PanelMeta, old: _Version, new: _Version
) -> dict[str, Any]:  # fmt: skip
    """第二部分；线上面板里本来就没有的因子（新增的）权重为 0，不影响分数，只在名单里写明。"""
    names = _newly_seedable(old.factors, new.factors)
    seeds = {
        name: store.panels.factor(source.panel_id, name, source.from_ms, source.to_ms)
        for name in names
    }
    live = store.panels.rows(meta.panel_id, meta.from_ms, meta.to_ms)
    effects = seed_effects(live, seeds, new.scorer, new.factors)
    changed = [item for item in effects if item.before != item.after]
    weights = {k: w.weight for k, w in new.scorer.rules.weight_of().items() if k in seeds}
    return {
        "live_panel_id": meta.panel_id, "seeded_factors": names, "weights": weights,
        "cells": len(effects), "cells_changed": len(changed),
        "max_abs_change": max(
            (abs(i.after - i.before) for i in changed
             if i.before is not None and i.after is not None), default=0,
        ),
        "effects": [asdict(item) for item in effects],
    }  # fmt: skip


def _run(ctx: CommandContext, store: ResearchStore, args: DiffArgs) -> dict[str, Any]:
    old, new = _load(args.old), _load(args.new)
    meta, _ = require_panel(store, args.panel_id)
    live = _live_panel(store, args, meta)
    split = split_holdout(meta.from_ms, meta.to_ms)
    params = {"panel_id": args.panel_id, "live_panel_id": args.live_panel_id,
              "scorers": {v.scorer.rules.scorer_version: v.scorer.config_hash
                          for v in (old, new)}}  # fmt: skip
    run = start_run(ctx, store, "diff", meta.data_hash, params, unseal_holdout=False)
    data = SealedData(store, ResearchReader(store.series, meta.symbol), split, run)
    rows = data.rows(args.panel_id, split.dev_from_ms, split.dev_to_ms)
    if not rows:
        raise StudyError(f"面板 {args.panel_id} 的开发区里没有数据；先续算面板")
    differing = compare_scores(old.score(rows), new.score(rows))
    same = {"cells": len(rows), "differing": len(differing), "identical": not differing,
            "examples": differing[:_MAX_LISTED]}  # fmt: skip
    seeded = None if live is None else _seed_part(store, meta, live, old, new)
    head = study_head(store, run, span_ms=(rows[0].ts_ms, rows[-1].ts_ms), n_bars=len(rows),
                      windows_h=(EMBARGO_H,), above={}, n_hypotheses=0)  # fmt: skip
    body = {"same_cells": same, "seed_effect": seeded}
    finish_run(ctx, store, run, replace(head, market_note=None), body)
    _log.info("scorer_diff_done", run_id=run.run_id, old=args.old, new=args.new,
              cells=len(rows), differing=len(differing),
              seed_cells=None if seeded is None else seeded["cells"],
              seed_changed=None if seeded is None else seeded["cells_changed"])  # fmt: skip
    return body


def run_scorer_diff(ctx: CommandContext, args: DiffArgs) -> dict[str, Any]:
    """登记一次运行、对拍、写报告，返回报告正文。

    Raises:
        StudyError: 面板或规则文件用不了，或给错了面板的种类。
    """
    store = open_store(ctx.settings.db_url)
    try:
        return _run(ctx, store, args)
    finally:
        store.close()


def _work(ctx: CommandContext, args: DiffArgs) -> None:
    """两版在同一格数据上有任何一处不同就以失败退出，脚本不看报告也能发现。"""
    body = run_scorer_diff(ctx, args)
    if not body["same_cells"]["identical"]:
        raise StudyError(f"{args.old} 与 {args.new} 在 {body['same_cells']['differing']} 格上不同")


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口；返回退出码。"""
    parser = argparse.ArgumentParser(prog="python -m research.scorer_diff",
                                     description="两版评分对拍")  # fmt: skip
    parser.add_argument("--panel", required=True, dest="panel_id", help="长历史面板标识")
    parser.add_argument("--old", default="scorer_v0_1", help="旧版本")
    parser.add_argument("--new", default="scorer_v0_2", help="新版本")
    parser.add_argument("--live", default=None, dest="live_panel_id",
                        help="线上面板标识；给了才算回灌带来的差异")  # fmt: skip
    ns = parser.parse_args(argv)
    args = DiffArgs(ns.panel_id, ns.old, ns.new, ns.live_panel_id)
    return run_standalone("scorer_diff", lambda ctx: _work(ctx, args))


if __name__ == "__main__":
    sys.exit(main())
