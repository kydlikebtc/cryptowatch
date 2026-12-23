"""评估规则文件（P4 规格 5.3 / 5.4）：分数的 IC、分档单调性、换手，以及留出集核对。

不带开封参数只算开发区；对回测定权的版本来说那是样本内的数字，不能当证据。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from itertools import pairwise
from pathlib import Path
from statistics import fmean
from typing import Any, Final, Literal

from common.logging import get_logger
from quant.factors.panel import PanelRow
from quant.factors.spec import FactorSet, load_factor_set
from quant.labels import Label
from quant.scorer.model import BAND_CODES, BandCode, LoadedScorer, scorer_filename
from quant.scorer.score import ScoreResult
from quant.series import HOUR_MS, OFFICIAL_STEP_MS
from quant.stats.effn import min_detectable_ic
from research.commands import CommandContext, EvalScorerArgs
from research.errors import StudyError
from research.reader import ResearchReader
from research.storage.engine import ResearchStore, open_store
from research.storage.panels import PanelMeta
from research.storage.runs import RunRecord
from research.study._fit_rules import fit_rules
from research.study._head import study_head
from research.study._inference import ic_test
from research.study._labels import GridSample, load_grid
from research.study._rules import study_rules
from research.study._rules_file import read_scorer, write_scorer
from research.study._scoring import score_panel
from research.study._sealed import SealedData, Segment, require_panel
from research.study.report import ReportHead, finish_run, start_run
from research.study.splits import EMBARGO_H, Split, split_holdout

__all__ = ["BandReturn", "ScorerEvaluation", "evaluate_scores", "run_eval_scorer"]

_log = get_logger(__name__)
_NOTES: Final = (
    "分数是正式格上按规则文件重算的，与线上同一份打分代码；覆盖率不足的格没有分数，不当 0。",
    "in_sample=true 的区段与该版本的训练区间重叠，数字偏乐观，不能当证据。",
    "分档收益每档都带样本数；窗口互相重叠，独立样本数约为 n ÷（窗口 ÷ 4 小时）。",
    "common 一节只用两版都有分数的格，才是同口径的比较；晋升由人决定，这里只列事实。",
)


@dataclass(frozen=True, slots=True)
class BandReturn:
    """一个分档之后的未来收益；样本不足时数字为 None。"""

    band: BandCode
    n: int
    avg_ret_pct: float | None
    up_share_pct: float | None


@dataclass(frozen=True, slots=True)
class ScorerEvaluation:
    """一个评分版本在一段样本上的表现。

    Attributes:
        scorer_version / config_hash: 版本标识。
        segment: "dev" / "holdout"。
        window_h: 标签窗口。
        n / n_eff: 分数非空且有标签的正式格数与有效样本数。
        ic / t_adj: 分数与未来收益的秩相关与 Newey–West 调整后的 t 值；算不出来为 None。
        bands: 五档，由空到多。
        monotonic: 有数据的各档平均收益是否单调不减；少于两档为 None。
        turnover: 相邻两格分档改变的占比；不足两格为 None。
        null_share: 覆盖率不足、分数为空的格占比。
    """

    scorer_version: str
    config_hash: str
    segment: Literal["dev", "holdout"]
    window_h: int
    n: int
    n_eff: float
    ic: float | None
    t_adj: float | None
    bands: tuple[BandReturn, ...]
    monotonic: bool | None
    turnover: float | None
    null_share: float


def _check_scores(scores: Sequence[ScoreResult]) -> None:
    if not scores:
        raise ValueError("没有分数可评估")
    if len({(s.scorer_version, s.config_hash) for s in scores}) > 1:
        raise ValueError("一次只能评估一个版本的分数")
    if any(not s.official for s in scores) or any(
        b.ts_ms <= a.ts_ms for a, b in pairwise(scores)
    ):  # fmt: skip
        raise ValueError("分数必须都在正式格上，且按时刻严格升序")


def _band_returns(pairs: Sequence[tuple[BandCode, float]], min_n: int) -> tuple[BandReturn, ...]:
    found = []
    for code in BAND_CODES:
        rets = [ret for band, ret in pairs if band == code]
        enough = len(rets) >= min_n
        up = 100 * sum(ret > 0 for ret in rets) / len(rets) if enough else None
        found.append(BandReturn(code, len(rets), fmean(rets) if enough else None, up))
    return tuple(found)


def _turnover(scores: Sequence[ScoreResult]) -> float | None:
    """只数真正相邻（隔 4 小时）、两格都有分档的。"""
    linked = [
        (a.band, b.band)
        for a, b in pairwise(scores)
        if b.ts_ms - a.ts_ms == OFFICIAL_STEP_MS and a.band is not None and b.band is not None
    ]
    return sum(a != b for a, b in linked) / len(linked) if linked else None


def evaluate_scores(
    scores: Sequence[ScoreResult],
    labels: Mapping[int, Label],
    window_h: int,
    segment: Literal["dev", "holdout"],
) -> ScorerEvaluation:
    """评估一串按时刻升序的正式分数。

    样本门槛沿用因子研究的规则：有效样本数不足只给 IC，不给 t；一档的格数不足不给收益。

    Args:
        labels: 正式格时刻 → 该窗口的标签；没有标签的格不在里面。

    Raises:
        ValueError: 一个分数都没有、没有升序、含预览格，或混了几个版本。
    """
    _check_scores(scores)
    rules = study_rules()
    pairs = [
        (s.score, s.band, labels[s.ts_ms].ret_pct)
        for s in scores
        if s.score is not None and s.band is not None and s.ts_ms in labels
    ]
    tested = ic_test(
        [float(score) for score, _, _ in pairs], [ret for _, _, ret in pairs], window_h,
        min_n_eff=rules.min_n_eff_test,
    )  # fmt: skip
    bands = _band_returns([(band, ret) for _, band, ret in pairs], rules.min_cut_n)
    means = [band.avg_ret_pct for band in bands if band.avg_ret_pct is not None]
    return ScorerEvaluation(
        scorer_version=scores[0].scorer_version, config_hash=scores[0].config_hash,
        segment=segment, window_h=window_h, n=len(pairs), n_eff=tested.n_eff, ic=tested.ic,
        t_adj=tested.t_adj, bands=bands,
        monotonic=all(a <= b for a, b in pairwise(means)) if len(means) > 1 else None,
        turnover=_turnover(scores),
        null_share=sum(s.score is None for s in scores) / len(scores),
    )  # fmt: skip


# ---------------------------------------------------------------- 命令
@dataclass(frozen=True, slots=True)
class _SegmentScores:
    """一个区段上各版本的分数与标签。"""

    segment: Segment
    rows: Sequence[PanelRow]
    grid: GridSample
    scores: Mapping[str, tuple[ScoreResult, ...]]

    def evaluations(self) -> dict[str, dict[int, ScorerEvaluation]]:
        """版本角色 → 窗口 → 评估。"""
        return {
            role: {h: evaluate_scores(found, labels, h, self.segment)
                   for h, labels in self.grid.labels.items()}
            for role, found in self.scores.items()
        }  # fmt: skip

    def common(self, window_h: int) -> dict[str, Any] | None:
        """两版都有分数的格上各评一次；没有对照版、或没有共同的格为 None。"""
        if len(self.scores) < 2:
            return None
        scored = [{s.ts_ms for s in found if s.score is not None} for found in self.scores.values()]
        shared = set.intersection(*scored)
        if not shared:
            return None
        return {
            role: asdict(evaluate_scores(
                [s for s in found if s.ts_ms in shared], self.grid.labels[window_h], window_h,
                self.segment,
            ))
            for role, found in self.scores.items()
        }  # fmt: skip


def _overlaps_training(scorer: LoadedScorer, from_ms: int, to_ms: int) -> bool:
    origin = scorer.rules.provenance
    return origin is not None and from_ms <= origin.train_to_ms and to_ms >= origin.train_from_ms


def _refuse_seen_holdout(scorers: Mapping[str, LoadedScorer], split: Split) -> None:
    """留出集必须整段晚于训练区间（再隔一段标签窗口），否则「样本外」是假的。

    Raises:
        StudyError: 某个版本训练时用到过这段数据；此时还没有登记开封。
    """
    for role, scorer in scorers.items():
        origin = scorer.rules.provenance
        if origin is None:
            continue
        clean_from = origin.train_to_ms + EMBARGO_H * HOUR_MS
        if split.holdout_from_ms < clean_from:
            raise StudyError(
                f"{role} 版 {scorer.rules.scorer_version} 训练到 {origin.train_to_ms}，这份面板的"
                f"留出集从 {split.holdout_from_ms} 开始，两者重叠；请用定权时的那份面板"
            )


def _report_segment(
    found: _SegmentScores, scorers: Mapping[str, LoadedScorer], target_h: int
) -> dict[str, Any]:
    first, last = found.rows[0].ts_ms, found.rows[-1].ts_ms
    versions = {}
    for role, by_window in found.evaluations().items():
        rows = [
            {**asdict(item), "min_detectable_ic": min_detectable_ic(item.n_eff)}
            for item in by_window.values()
        ]
        overlap = _overlaps_training(scorers[role], first, last)
        versions[role] = {"in_sample": overlap, "windows": rows}
    return {"from_ms": first, "to_ms": last, "cells": len(found.rows), "versions": versions,
            "common": found.common(target_h)}  # fmt: skip


def _checked_copy(
    raw: Mapping[str, Any], held: ScorerEvaluation, path: Path, factors: FactorSet
) -> dict[str, Any]:
    """把留出集结果写进规则文件的副本；写不了时说明原因。原文件不动。"""
    if raw.get("provenance") is None:
        return {"written": False, "reason": "先验版本没有训练出处，不写留出集结果"}
    if held.ic is None or held.t_adj is None:
        return {"written": False, "reason": f"留出集只有 {held.n} 格有分数与标签，算不出 t"}
    holdout = {"checked": True, "ic": held.ic, "t_adj": held.t_adj, "n_eff": int(held.n_eff)}
    data = {**raw, "provenance": {**raw["provenance"], "holdout": holdout}}
    loaded = write_scorer(path, data, factors)
    return {
        "written": True, "file": path.name, "evaluated_config_hash": held.config_hash,
        "config_hash": loaded.config_hash, "status": loaded.rules.status,
        "reason": "内容变了，配置哈希随之改变，线上会当成新版本从头记录；"
                  "status 不自动改，晋升由人决定",
    }  # fmt: skip


@dataclass(frozen=True, slots=True)
class _Plan:
    """登记之前就定下来的东西：评哪几版、用哪份面板、怎么切。"""

    factors: FactorSet
    raw: Mapping[str, Any]
    scorers: Mapping[str, LoadedScorer]
    meta: PanelMeta
    split: Split
    windows_h: tuple[int, ...]

    @property
    def target_h(self) -> int:
        """主目标窗口，以被评的那一版为准。"""
        return self.scorers["candidate"].rules.target_h

    @property
    def versions(self) -> dict[str, list[str]]:
        """版本角色 → [版本名, 配置哈希]。"""
        return {k: [s.rules.scorer_version, s.config_hash] for k, s in self.scorers.items()}


def _plan(store: ResearchStore, args: EvalScorerArgs) -> _Plan:
    """核对前提；任何一条不满足都在登记（和开封）之前拒绝。"""
    factors = load_factor_set()
    raw, candidate = read_scorer(args.scorer_file, factors)
    scorers = {"candidate": candidate}
    if args.baseline_file is not None:
        scorers["baseline"] = read_scorer(args.baseline_file, factors)[1]
    windows = tuple(sorted({candidate.rules.target_h, *fit_rules().aux_windows_h}))
    meta = require_panel(store, args.panel_id, factors)
    split = split_holdout(meta.from_ms, meta.to_ms, embargo_h=max(EMBARGO_H, *windows))
    if args.unseal_holdout:
        _refuse_seen_holdout(scorers, split)
    return _Plan(factors, raw, scorers, meta, split, windows)


def _segments(data: SealedData, plan: _Plan) -> list[_SegmentScores]:
    found, panel_id = [], plan.meta.panel_id
    for segment, start, end in data.spans():
        rows = tuple(row for row in data.rows(panel_id, start, end) if row.official)
        if not rows:
            raise StudyError(f"面板 {panel_id} 在 [{start}, {end}] 里没有数据；先续算面板")
        grid = load_grid(data, study_rules(), plan.windows_h, start, end)
        scores = {role: score_panel(rows, s, plan.factors) for role, s in plan.scorers.items()}
        found.append(_SegmentScores(segment, rows, grid, scores))
    return found


def _holdout_copy(plan: _Plan, held: _SegmentScores, run_dir: Path) -> dict[str, Any]:
    """在留出集上核对被评的那一版，结果写进规则文件的副本。"""
    result = evaluate_scores(
        held.scores["candidate"], held.grid.labels[plan.target_h], plan.target_h, "holdout"
    )
    path = run_dir / scorer_filename(result.scorer_version)
    copy = _checked_copy(plan.raw, result, path, plan.factors)
    _log.info("scorer_holdout_checked", scorer_version=result.scorer_version, n=result.n,
              ic=result.ic, t_adj=result.t_adj, written=copy["written"])  # fmt: skip
    return copy


def _head(
    store: ResearchStore, run: RunRecord, plan: _Plan, segments: Sequence[_SegmentScores],
    reports: Mapping[Segment, Mapping[str, Any]],
) -> ReportHead:  # fmt: skip
    """报告头；假设个数 = 给出了 t 的「版本 × 窗口 × 区段」。"""
    tested = sum(
        row["t_adj"] is not None
        for part in reports.values() for version in part["versions"].values()
        for row in version["windows"]
    )  # fmt: skip
    return study_head(
        store, run, span_ms=(segments[0].rows[0].ts_ms, segments[-1].rows[-1].ts_ms),
        n_bars=sum(len(s.rows) for s in segments), windows_h=plan.windows_h,
        above={ts: up for s in segments for ts, up in s.grid.above.items()}, n_hypotheses=tested,
    )  # fmt: skip


def _run(ctx: CommandContext, store: ResearchStore, args: EvalScorerArgs) -> None:
    plan = _plan(store, args)
    params = {"panel_id": plan.meta.panel_id, "scorers": plan.versions,
              "windows_h": list(plan.windows_h)}  # fmt: skip
    run = start_run(
        ctx, store, "eval", plan.meta.data_hash, params, unseal_holdout=args.unseal_holdout
    )
    data = SealedData(store, ResearchReader(store.series, plan.meta.symbol), plan.split, run)
    segments = _segments(data, plan)
    run_dir = ctx.settings.runs_dir / run.run_id
    copy = _holdout_copy(plan, segments[-1], run_dir) if args.unseal_holdout else None
    reports = {s.segment: _report_segment(s, plan.scorers, plan.target_h) for s in segments}
    head = _head(store, run, plan, segments, reports)
    body = {"notes": list(_NOTES), "panel_id": plan.meta.panel_id, "scorers": plan.versions,
            "target_h": plan.target_h, "split": asdict(plan.split), "segments": reports,
            "holdout": {"unsealed": args.unseal_holdout, "opens_this_data": head.holdout_opens,
                        "opens_all_data": head.holdout_opens_all},
            "holdout_copy": copy}  # fmt: skip
    finish_run(ctx, store, run, head, body)


def run_eval_scorer(ctx: CommandContext, args: EvalScorerArgs) -> int:
    """`eval scorer` 命令。开封时才算留出集，并把结果写进规则文件副本的 `provenance.holdout`。

    副本写在本次运行的产物目录里；`status` 不会自动改成 calibrated（晋升条件见规格 5.4）。

    Raises:
        StudyError: 面板的因子集版本与规则文件不一致。
    """
    store = open_store(ctx.settings.db_url)
    try:
        _run(ctx, store, args)
    finally:
        store.close()
    return 0
