"""长回放（P4 规格 4.8）：用研究库导出的长历史 K 线跑**与线上完全相同**的 P2 计算器与哨兵引擎。

`python -m market.p4 long-replay --bars <导出目录> --out <产物目录>`

- 输入：`research export bars` 的目录（15m / 1h K 线、OI、DVOL）；4h / 1d / 1w 由 1h 聚合。
- 每 15 分钟推进一步，时刻来自数据本身：不读系统时钟、不写库、不发布、不推送。
- 产物（格式 `p4-exchange-1`）：`events.jsonl`、`p2_metrics.jsonl`（每个整点一格）、`pivots.jsonl`，
  最后写 `summary.json`——规则版本、没有求值的规则与原因、与线上不同的内容、各文件的行数与校验和。
  没有 `summary.json` 的目录是没跑完的，读取方会拒绝。同一份数据回放两次，四个文件逐字节相同。

依赖 P2 的两个内部接口：输入视图 `Frame` 与步进器 `Stepper`（经由 `Runner`），只调用、不修改。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from common.logging import get_logger
from market.p4._exchange_io import load_export, prepare_directory, write_lines, write_text
from market.p4._longframes import (
    Freshness,
    LongFrames,
    LongSeries,
    build_series,
    is_needed,
    keep_windows,
    needed_by,
)
from market.p4._replay_gaps import KindTally, limits_of, rule_gaps
from market.p4._replay_rows import RowTaker, StepRows, steps
from market.rules.structure_model import StructureRules
from market.runtime.p2.calcs import Calcs
from market.runtime.p2.runner import Runner, step_times
from market.runtime.tuning import MINUTE_MS, Tuning
from market.sentinel.registry import Registry
from market.sentinel.types import EngineCfg
from quant.exchange import (
    EVENTS_FILE,
    EXCHANGE_FORMAT,
    METRICS_FILE,
    PIVOTS_FILE,
    SUMMARY_FILE,
    ProductFile,
    ReplaySummary,
    dump_note,
    encode_event,
    encode_metric,
    encode_pivot,
)

__all__ = ["ReplayRules", "load_long_series", "replay_times", "run_long_replay"]

_log = get_logger(__name__)
_PROGRESS_STEPS: Final = 10_000


@dataclass(frozen=True, slots=True)
class ReplayRules:
    """回放用的规则与参数，与线上同一份。"""

    structure: StructureRules
    sentinels: EngineCfg
    tuning: Tuning


def load_long_series(directory: Path, rules: StructureRules) -> LongSeries:
    """读导出目录里长回放要用的序列。

    Raises:
        ExchangeFileError: 目录不完整、内容与清单不符，或没有主序列。
    """
    needed = needed_by(rules)
    return build_series(load_export(directory, lambda entry: is_needed(entry, needed)), rules)


def replay_times(series: LongSeries, rules: ReplayRules) -> range:
    """全部步进时刻：从主序列最早一根条开盘起，到最后一根 15m 条收盘为止。"""
    primary = rules.structure.primary
    quarters = series.bars[primary.venue, primary.market, "15m"]
    hours = series.bars.get((primary.venue, primary.market, "1h"), quarters)
    first = min(quarters[0].open_ms, hours[0].open_ms)
    return step_times(first, quarters[-1].close_ms, rules.tuning.p2_step_min * MINUTE_MS)


@dataclass(slots=True)
class _Products:
    """攒下来的产物行与各自的计数。六年约八十万短行，内存放得下；跑完才写盘，不留半截文件。"""

    events: list[str] = field(default_factory=list)
    metrics: list[str] = field(default_factory=list)
    pivots: list[str] = field(default_factory=list)
    by_rule: Counter[str] = field(default_factory=Counter)
    by_level: Counter[str] = field(default_factory=Counter)
    by_metric: Counter[str] = field(default_factory=Counter)

    def add(self, rows: StepRows) -> None:
        """记一步的产物。"""
        self.events.extend(map(encode_event, rows.events))
        self.metrics.extend(map(encode_metric, rows.metrics))
        self.pivots.extend(map(encode_pivot, rows.pivots))
        self.by_rule.update(event.rule_id for event in rows.events)
        self.by_metric.update(line.metric for line in rows.metrics)
        self.by_level.update(pivot.level for pivot in rows.pivots)

    def write(self, out: Path) -> dict[str, ProductFile]:
        """写三个文件，返回行数与校验和。"""
        groups = {EVENTS_FILE: self.events, METRICS_FILE: self.metrics, PIVOTS_FILE: self.pivots}
        written = {name: write_lines(out / name, lines) for name, lines in groups.items()}
        return {name: ProductFile(rows=n, checksum=digest) for name, (n, digest) in written.items()}


def _counts(counter: Counter[str]) -> dict[str, int]:
    return dict(sorted(counter.items()))


def _summary(
    series: LongSeries, rules: ReplayRules, times: range, tally: KindTally, made: _Products,
    files: dict[str, ProductFile],
) -> ReplaySummary:  # fmt: skip
    always, partly = rule_gaps(tally, series, rules.structure)
    dev_end = series.dev_end_ms  # 越界与否按产物自己的末时刻重判，不照抄清单
    return ReplaySummary(
        format=EXCHANGE_FORMAT, symbol=series.symbol, data_hash=series.data_hash,
        from_ms=times[0], to_ms=times[-1], step_min=rules.tuning.p2_step_min, steps=tally.steps,
        rule_versions={
            "structure": rules.structure.rule_version, "sentinels": rules.sentinels.rule_version,
        },
        skipped_rules=always, partly_skipped_rules=partly,
        limits=limits_of(series, rules.structure, made.by_metric),
        events=_counts(made.by_rule), pivots=_counts(made.by_level),
        metrics=_counts(made.by_metric), files=files, dev_end_ms=dev_end,
        past_dev_end=None if dev_end is None else times[-1] > dev_end,
    )  # fmt: skip


def run_long_replay(
    series: LongSeries, calcs: Calcs, rules: ReplayRules, out: Path
) -> ReplaySummary:
    """回放整段历史并把产物写进 `out`，返回汇总。

    Raises:
        ExchangeFileError: 输出目录非空或写盘失败。
        Exception: 计算器或规则抛出的异常原样上抛，此时不写任何产物。
    """
    times = replay_times(series, rules)
    prepare_directory(out)
    windows = keep_windows(rules.structure, rules.sentinels, rules.tuning)
    frames = LongFrames(series, rules.structure, Freshness.of(rules.tuning), windows)
    runner = Runner(calcs, rules.structure, rules.sentinels, series.symbol)
    # 宏观哨兵没有历史日历可用，不参与回放，但要列进「没求值的规则」
    listed = Registry((*calcs.registry.specs, *calcs.macro_registry.specs))
    taker, tally, made = RowTaker(rules.structure), KindTally(listed), _Products()
    _log.info("long_replay_started", symbol=series.symbol, data_hash=series.data_hash,
              from_ms=times[0], to_ms=times[-1], steps=len(times),
              step_min=rules.tuning.p2_step_min)  # fmt: skip
    for frame, result in steps(runner, frames, times):
        made.add(taker.take(frame, result))
        tally.add(result.snapshot.available)
        if tally.steps % _PROGRESS_STEPS == 0:
            _log.info("long_replay_progress", steps=tally.steps, of=len(times),
                      at_ms=frame.now_ms, events=len(made.events))  # fmt: skip
    summary = _summary(series, rules, times, tally, made, made.write(out))
    write_text(out / SUMMARY_FILE, dump_note(summary))
    _log.info(
        "long_replay_done", out=str(out), steps=summary.steps, events=summary.events,
        pivots=summary.pivots, points=len(made.metrics),
        skipped_rules={gap.rule_id: gap.reason for gap in summary.skipped_rules},
        partly_skipped_rules=[gap.rule_id for gap in summary.partly_skipped_rules],
        limits=list(summary.limits),
    )  # fmt: skip
    return summary
