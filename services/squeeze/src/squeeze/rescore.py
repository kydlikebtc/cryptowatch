"""离线重打分：用任意规则文件对留存的打分输入重算分数与阶段，与另一版对比（P6 规格第 5 节）。

    python -m squeeze.rescore --rules 新规则.json [--baseline 旧规则.json] [--days 30] [--json]

不给 `--baseline` 就与线上当时的结果比。库以只读方式打开，不影响常驻服务。

- 评分走线上同一个函数（`squeeze.candidate.score_facts`）。留存时的规则版本与给出的某份规则相同时，
  逐个合约核对分数与阶段；对不上说明规则内容改了却没换版本号，或代码变了，命令以 1 退出。
- 「进入某阶段」用线上同一套判断，但留存比扫描稀，看到的进入时刻最多晚一个留存间隔，两次留存之间
  进去又出来的看不到；允许的断档相应放宽。
- 之后的涨跌取留存的全市场价格，没有盘中高低点，所以不给最大有利 / 不利波动。
- 样本不足 30 条只给条数，不给胜率与平均。
- 只有当时入围深扫的合约才有输入：改粗筛条件的效果在这里看不出来。
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import math
import sys
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby, pairwise
from pathlib import Path
from statistics import median
from typing import Any, Final

from pydantic import ValidationError

from common.clock import SystemClock
from common.logging import get_logger
from contract import SqueezeCandidate, SqueezeRules, StageCode, StageEdge, sample_tag_of
from squeeze.benchmarks import END_TOLERANCE_MS, SnapshotBenchmarks
from squeeze.candidate import score_facts
from squeeze.inputs import StoredScore, decode_inputs
from squeeze.perf import ReturnSample, return_figures, stage_edge
from squeeze.rescore_text import render
from squeeze.rules import RulesError, load_rules
from squeeze.signals import plan_signals
from squeeze.spells import track_stages
from squeeze.storage import (
    ArchiveRepo,
    ContractKey,
    RoundPrices,
    ScoreInputs,
    SignalDraft,
    SignalKey,
    SqueezeRepo,
    StageSpell,
    StorageError,
    open_read_only,
)
from squeeze.tools import EXIT_CONFIG, EXIT_FAILED, EXIT_OK, ToolSettings, start_logging
from squeeze.windows import MIN_MS, window_bounds

_log = get_logger("squeeze.rescore")

_DAY_MS: Final = 86_400_000
_MAX_EXAMPLES: Final = 5
_PROGRESS_EVERY: Final = 500
_GAP_ROUNDS: Final = 2.5
"""允许漏掉两份留存仍算连续，与线上「漏两轮」同一尺度。"""
RECORDED: Final = "线上记录"


@dataclass(frozen=True, slots=True)
class WindowSummary:
    """某阶段的进入信号在一个窗口上的结果。"""

    window_h: int
    filled: int
    figures: Mapping[str, float] | None
    """键同 `WindowStats`；样本不足时为 None。"""
    edge: StageEdge


@dataclass(frozen=True, slots=True)
class StageSummary:
    """一版规则下某个阶段的概况。"""

    stage: StageCode
    seen: int
    """合约 × 留存份数。"""
    entries: int
    """记成信号的进入次数。"""
    windows: tuple[WindowSummary, ...]


@dataclass(frozen=True, slots=True)
class SideSummary:
    """参与对比的一版。"""

    label: str
    checked: int
    """留存时用的就是这一版规则、因而能逐值核对的合约数。"""
    mismatched: int
    examples: tuple[str, ...]
    stages: tuple[StageSummary, ...]


@dataclass(frozen=True, slots=True)
class RescoreReport:
    """两版对比的结果。"""

    rounds: int
    contracts: int
    first_ms: int | None
    last_ms: int | None
    broken: int
    """内容损坏、没能读出来的留存份数。"""
    score_changed: int
    stage_changed: int
    transitions: Mapping[str, int]
    """「旧阶段→新阶段」→ 合约数，只列有变化的。"""
    baseline: SideSummary
    candidate: SideSummary

    @property
    def consistent(self) -> bool:
        return self.baseline.mismatched == self.candidate.mismatched == 0


@dataclass(frozen=True, slots=True)
class _Pacing:
    """由留存的疏密定下的两个容差。"""

    gap_min: int
    end_tolerance_ms: int


def pacing(times: Sequence[int], stage_gap_min: int) -> _Pacing:
    """留存越稀，允许的断档与终点价的偏差越宽。"""
    steps = [b - a for a, b in pairwise(sorted(set(times)))]
    step_ms = median(steps) if steps else 0
    return _Pacing(
        gap_min=max(stage_gap_min, math.ceil(step_ms * _GAP_ROUNDS / MIN_MS)),
        end_tolerance_ms=max(END_TOLERANCE_MS, int(step_ms / 2) + MIN_MS),
    )


class _Outlook:
    """进入之后的涨跌与同期基准，全部取自留存的价格。"""

    def __init__(self, archive: ArchiveRepo, tolerance_ms: int) -> None:
        self._benchmarks = SnapshotBenchmarks(archive, tolerance_ms)

        @lru_cache(maxsize=256)
        def near(exchange: str, at_ms: int) -> RoundPrices | None:
            try:
                return archive.prices_near(exchange, at_ms, tolerance_ms)
            except ValueError as exc:
                _log.error("prices_broken", exchange=exchange, at_ms=at_ms, error=str(exc))
                return None

        self._near = near

    def sample(self, entry: SignalDraft, window_h: int) -> ReturnSample | None:
        """还没到期、停机没留存、已下架的都没有结果。"""
        _, end_ms = window_bounds(entry.triggered_ms, window_h)
        end = self._near(entry.exchange, end_ms)
        price = None if end is None else end.prices.get(entry.inst_id)
        if price is None or entry.price <= 0:
            return None
        return ReturnSample(
            sym=entry.sym,
            triggered_ms=entry.triggered_ms,
            ret_pct=(price / entry.price - 1) * 100,
            benchmark=self._benchmarks.of(entry.exchange, entry.triggered_ms, window_h),
        )


class _Side:
    """一版规则沿时间走一遍：评分、核对、跟踪阶段、记下进入。"""

    def __init__(self, label: str, rules: SqueezeRules | None, live: SqueezeRules) -> None:
        """`rules` 为 None 时用线上记录的分数与阶段；冷却期等信号口径取 `rules` 或 `live`。"""
        self.label = label
        self._rules = rules
        self._live = rules or live
        self.checked = 0
        self.mismatched = 0
        self.examples: list[str] = []
        self.seen: Counter[StageCode] = Counter()
        self.entries: list[SignalDraft] = []
        self._spells: dict[ContractKey, StageSpell] = {}
        self._last: dict[SignalKey, int] = {}

    def score(self, stored: ScoreInputs, rows: Sequence[StoredScore]) -> list[SqueezeCandidate]:
        """给一份留存评分；规则版本与留存时相同就顺带核对。"""
        cands = [score_facts(r.facts, self._live, updated_ms=stored.at_ms) for r in rows]
        if self._rules is None:
            return [
                c.model_copy(update={"squeeze_score": r.score, "stage_code": r.stage})
                for c, r in zip(cands, rows, strict=True)
            ]
        if stored.rule_version == self._rules.rule_version:
            self._check(stored, rows, cands)
        return cands

    def _check(
        self, stored: ScoreInputs, rows: Sequence[StoredScore], cands: Sequence[SqueezeCandidate]
    ) -> None:
        self.checked += len(rows)
        for row, cand in zip(rows, cands, strict=True):
            if (row.score, row.stage) == (cand.squeeze_score, cand.stage_code):
                continue
            self.mismatched += 1
            if len(self.examples) < _MAX_EXAMPLES:
                self.examples.append(
                    f"{stored.exchange}:{cand.inst_id}@{stored.at_ms} 线上 {row.score}/{row.stage}"
                    f"，重算 {cand.squeeze_score}/{cand.stage_code}"
                )

    def advance(
        self, scored: Mapping[Any, Sequence[SqueezeCandidate]], now_ms: int, gap_min: int
    ) -> None:
        """记下这一轮各阶段的合约与新的进入。"""
        cands = [c for group in scored.values() for c in group]
        self.seen.update(c.stage_code for c in cands)
        tracking = track_stages(
            scored,
            tuple(self._spells.values()),
            now_ms=now_ms,
            gap_min=gap_min,
            understated=frozenset((c.exchange, c.inst_id) for c in cands if c.missing_factors),
        )
        self._spells.update({s.key: s for s in tracking.spells})
        signals = self._live.signals
        drafts = plan_signals(
            cands,
            self._last,
            now_ms=now_ms,
            cooldown_h=signals.cooldown_h,
            repeat_in_stage=signals.repeat_in_stage,
            entries=tracking.entries,
        )
        self._last.update({d.key: now_ms for d in drafts})
        # 快照没用，留着会随天数占满内存。
        self.entries.extend(dataclasses.replace(d, snapshot_json="") for d in drafts)

    def summary(self, outlook: _Outlook, rules: SqueezeRules) -> SideSummary:
        """按规则里的阶段顺序汇总；窗口取自 `rules`，两版用同一套才好比。"""
        stages = tuple(
            StageSummary(
                stage=meta.code,
                seen=self.seen[meta.code],
                entries=sum(e.stage_code == meta.code for e in self.entries),
                windows=tuple(
                    _window([e for e in self.entries if e.stage_code == meta.code], w, outlook)
                    for w in sorted(rules.signals.windows_h)
                ),
            )
            for meta in rules.stages
        )
        return SideSummary(self.label, self.checked, self.mismatched, tuple(self.examples), stages)


def _window(entries: Sequence[SignalDraft], window_h: int, outlook: _Outlook) -> WindowSummary:
    samples = [s for e in entries if (s := outlook.sample(e, window_h)) is not None]
    thin = sample_tag_of(len(samples)) == "insufficient"
    return WindowSummary(
        window_h=window_h,
        filled=len(samples),
        figures=None if thin else return_figures(samples, window_h),
        edge=stage_edge(samples, window_h),
    )


class _Diff:
    """逐个合约比较两版的分数与阶段。"""

    def __init__(self) -> None:
        self.contracts = 0
        self.scores = 0
        self.transitions: Counter[str] = Counter()

    def add(self, old: Sequence[SqueezeCandidate], new: Sequence[SqueezeCandidate]) -> None:
        self.contracts += len(new)
        for a, b in zip(old, new, strict=True):
            self.scores += a.squeeze_score != b.squeeze_score
            if a.stage_code != b.stage_code:
                self.transitions[f"{a.stage_code}→{b.stage_code}"] += 1


def _rounds(
    archive: ArchiveRepo, since_ms: int, broken: list[int]
) -> Iterator[tuple[int, list[tuple[ScoreInputs, tuple[StoredScore, ...]]]]]:
    """按时刻逐轮读出；损坏的那份跳过并记下来。"""
    for at_ms, group in groupby(archive.inputs_since(since_ms), key=lambda s: s.at_ms):
        rows: list[tuple[ScoreInputs, tuple[StoredScore, ...]]] = []
        for stored in group:
            try:
                rows.append((stored, decode_inputs(stored)))
            except ValueError as exc:
                broken.append(at_ms)
                _log.error(
                    "score_inputs_broken", exchange=stored.exchange, at_ms=at_ms, error=str(exc)
                )
        if rows:
            yield at_ms, rows


def rescore(
    archive: ArchiveRepo,
    rules: SqueezeRules,
    baseline: SqueezeRules | None = None,
    *,
    since_ms: int = 0,
) -> RescoreReport:
    """对 `since_ms` 起的留存重算并对比。

    Args:
        archive: 留存库。
        rules: 要评估的规则。
        baseline: 对照的规则；None 为线上当时的结果。
        since_ms: 只看这一刻之后的留存。
    """
    pace = pacing(archive.inputs_times(since_ms), rules.signals.stage_gap_min)
    label = RECORDED if baseline is None else f"规则 {baseline.rule_version}"
    old = _Side(label, baseline, rules)
    new = _Side(f"规则 {rules.rule_version}", rules, rules)
    diff, broken, seen_ms = _Diff(), list[int](), list[int]()
    for at_ms, group in _rounds(archive, since_ms, broken):
        seen_ms.append(at_ms)
        before = {s.exchange: old.score(s, rows) for s, rows in group}
        after = {s.exchange: new.score(s, rows) for s, rows in group}
        for exchange, cands in after.items():
            diff.add(before[exchange], cands)
        old.advance(before, at_ms, pace.gap_min)
        new.advance(after, at_ms, pace.gap_min)
        if len(seen_ms) % _PROGRESS_EVERY == 0:  # 半年的留存要算一两分钟
            _log.info("rescore_progress", rounds=len(seen_ms), at_ms=at_ms)
    outlook = _Outlook(archive, pace.end_tolerance_ms)
    report = RescoreReport(
        rounds=len(seen_ms),
        contracts=diff.contracts,
        first_ms=seen_ms[0] if seen_ms else None,
        last_ms=seen_ms[-1] if seen_ms else None,
        broken=len(broken),
        score_changed=diff.scores,
        stage_changed=diff.transitions.total(),
        transitions=dict(diff.transitions.most_common()),
        baseline=old.summary(outlook, rules),
        candidate=new.summary(outlook, rules),
    )
    _log.info(
        "rescore_done",
        rounds=report.rounds,
        contracts=report.contracts,
        broken=report.broken,
        score_changed=report.score_changed,
        stage_changed=report.stage_changed,
        checked=new.checked + old.checked,
        mismatched=new.mismatched + old.mismatched,
        gap_min=pace.gap_min,
    )
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m squeeze.rescore", description="用任意规则文件对留存的打分输入重算并对比"
    )
    parser.add_argument("--rules", type=Path, help="要评估的规则文件，缺省为现行规则")
    parser.add_argument("--baseline", type=Path, help="对照的规则文件，缺省与线上当时的结果比")
    parser.add_argument("--db", help="数据库地址，缺省取 SQUEEZE_DB_URL")
    parser.add_argument("--days", type=_positive, help="只看最近多少天，缺省看全部留存")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    return parser


def _positive(text: str) -> float:
    value = float(text)
    if not value > 0 or math.isinf(value):
        raise argparse.ArgumentTypeError("必须是正数")
    return value


def _to_json(report: RescoreReport) -> str:
    def plain(value: object) -> object:
        if isinstance(value, StageEdge):
            return value.model_dump()
        raise TypeError(type(value).__name__)

    return json.dumps(dataclasses.asdict(report), ensure_ascii=False, indent=2, default=plain)


def main(argv: Sequence[str] | None = None) -> int:
    args: Any = build_parser().parse_args(argv)
    start_logging("squeeze-rescore")
    logging.getLogger("squeeze.benchmarks").setLevel(logging.WARNING)  # 几千个窗口各打一条
    try:
        settings = ToolSettings()
        rules = load_rules(args.rules or settings.rules_path)
        baseline = None if args.baseline is None else load_rules(args.baseline)
    except (ValidationError, RulesError) as exc:
        _log.error("config_error", error=type(exc).__name__, detail=str(exc))
        return EXIT_CONFIG
    since_ms = 0 if args.days is None else SystemClock().now_ms() - int(args.days * _DAY_MS)
    try:
        repo = SqueezeRepo(open_read_only(args.db or settings.db_url))
    except StorageError as exc:
        _log.error("command_failed", error=str(exc))
        return EXIT_FAILED
    try:
        report = rescore(repo.archive, rules, baseline, since_ms=since_ms)
    finally:
        repo.close()
    sys.stdout.write(f"{_to_json(report) if args.json else render(report)}\n")
    return EXIT_OK if report.consistent else EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
