"""一轮扫描的编排（规格 4.2–4.4）：采集 → 粗筛 → 深扫 → 评分 → 对照阶段记录 → 合并 → 回填 →
落库 → 信号 → 组块。

只依赖 `ExchangeCollector` 协议；一个交易所整体失败、单个标的缺数据都不会中断整轮，
而是记日志并写进 `run.errors`。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, get_args

from common.clock import Clock
from common.logging import get_logger
from contract import (
    CoreBlock,
    DataHealth,
    Exchange,
    ExchangeCounts,
    RunInfo,
    SqueezeBlock,
    SqueezeCandidate,
    SqueezeRules,
)
from squeeze.attribution import BackfillConfig, BackfillReport, backfill
from squeeze.collecting import (
    MAX_ATTEMPTS,
    ExchangeScan,
    ScanBudget,
    ScanInterruptedError,
    attempts,
    collect,
    exchange_of,
)
from squeeze.domain import ExchangeCollector
from squeeze.inputs import keep_round
from squeeze.merge import MergeResult, merge_dual
from squeeze.past_prices import load_past_prices
from squeeze.perf import stage_perf
from squeeze.signals import record_signals, to_signal_row
from squeeze.source_state import drain_errors, source_health
from squeeze.spells import StageTracking, follow_stages
from squeeze.stats import stage_stats
from squeeze.storage import RunRecord, SqueezeRepo
from squeeze.windows import expired_windows

_log = get_logger(__name__)
_EXCHANGES: Final[tuple[str, ...]] = get_args(Exchange)
_DAY_MS: Final = 86_400_000
_MAX_ERRORS_IN_LOG: Final = 5


@dataclass(frozen=True, slots=True)
class ScanResult:
    """一轮扫描的产出：两个块的 payload，以及哪些交易所真的拿到了数据。"""

    squeeze: SqueezeBlock
    core: CoreBlock
    scored: tuple[Exchange, ...]
    """本轮至少评出一个合约的交易所；为空是没有合约入围，一所都没采到则抛 `SourcesDownError`。"""


class SourcesDownError(RuntimeError):
    """没有一个交易所采到数据，这一轮不要了，也没有榜单可发。

    `core` 如实写着各数据源不可用，调用方应当照常发布它。
    """

    def __init__(self, core: CoreBlock) -> None:
        super().__init__("；".join(h.error or h.source for h in core.data_health))
        self.core = core


@dataclass(frozen=True, slots=True)
class _Gathered:
    """一次没被打断的尝试，落库之前的全部结果。"""

    started_ms: int
    scans: tuple[ExchangeScan, ...]
    tracking: StageTracking
    merged: MergeResult
    backfilled: BackfillReport


def _listed(candidates: Sequence[SqueezeCandidate], rules: SqueezeRules) -> list[SqueezeCandidate]:
    """进榜单的候选：非 WATCH，或总分达到 list_min_score。"""
    return [
        c for c in candidates if c.stage_code != "WATCH" or c.squeeze_score >= rules.list_min_score
    ]


def _counts(scans: Sequence[ExchangeScan], attr: str) -> dict[str, int]:
    counts = dict.fromkeys(_EXCHANGES, 0)
    for scan in scans:
        value = getattr(scan, attr)
        counts[scan.exchange] = value if isinstance(value, int) else len(value)
    return counts


def _run_record(
    scans: Sequence[ExchangeScan],
    rules: SqueezeRules,
    started_ms: int,
    finished_ms: int,
    errors: tuple[str, ...],
) -> RunRecord:
    universe, deep = _counts(scans, "universe"), _counts(scans, "candidates")
    return RunRecord(
        started_ms=started_ms,
        finished_ms=finished_ms,
        rule_version=rules.rule_version,
        universe_binance=universe["binance"],
        universe_okx=universe["okx"],
        deep_binance=deep["binance"],
        deep_okx=deep["okx"],
        errors=errors,
    )


def _build_block(
    repo: SqueezeRepo,
    run_id: int,
    record: RunRecord,
    merged: MergeResult,
    rules: SqueezeRules,
    give_up_h: float,
) -> SqueezeBlock:
    """从库里读回最近信号与统计，组装 squeeze 块。"""
    signal_rules, now_ms = rules.signals, record.finished_ms
    perf_since = now_ms - max(signal_rules.perf_periods_d, default=0) * _DAY_MS
    run = RunInfo(
        id=str(run_id),
        started_ms=record.started_ms,
        finished_ms=record.finished_ms,
        duration_ms=max(0, record.finished_ms - record.started_ms),
        rule_version=record.rule_version,
        universe=ExchangeCounts(binance=record.universe_binance, okx=record.universe_okx),
        deep_scanned=ExchangeCounts(binance=record.deep_binance, okx=record.deep_okx),
        errors=record.errors,
    )
    signals = tuple(
        # 与本轮回填用同一个时刻判断：否则会把「这一轮还试过」的窗口说成已放弃。
        to_signal_row(s, given_up_h=expired_windows(s, signal_rules, run.started_ms, give_up_h))
        for s in repo.recent_signals(signal_rules.max_rows)
    )
    return SqueezeBlock(
        run=run,
        rules=rules,
        candidates=merged.candidates,
        dual=merged.dual,
        signals=signals,
        stage_stats=stage_stats(
            repo.signals_since(now_ms - signal_rules.stats_days * _DAY_MS), rules
        ),
        stage_perf=stage_perf(
            repo.signals_since(perf_since, rule_version=rules.rule_version), rules, now_ms=now_ms
        ),
        unpaired=merged.unpaired,
    )


def _apply_stages(
    repo: SqueezeRepo, scans: Sequence[ExchangeScan], rules: SqueezeRules, now_ms: int
) -> tuple[StageTracking, MergeResult]:
    """对照阶段记录（整体失败的交易所不交进去，它的记录原样不动），再挑出榜单并做双所合并。"""
    tracking = follow_stages(
        repo,
        {s.exchange: s.candidates for s in scans if s.failure is None},
        rules.signals,
        now_ms=now_ms,
        understated=frozenset(key for s in scans for key in s.understated),
    )
    candidates = tracking.stamp([c for s in scans for c in s.candidates])
    return tracking, merge_dual(_listed(candidates, rules), rules)


def _persist(
    repo: SqueezeRepo,
    record: RunRecord,
    merged: MergeResult,
    tracking: StageTracking,
    rules: SqueezeRules,
) -> tuple[int, tuple[int, ...]]:
    """本轮落库，返回（扫描 id，新信号 id）。先写信号后写阶段记录，理由见 `follow_stages`。"""
    run_id = repo.save_run(record)
    repo.replace_candidates(run_id, merged.candidates)
    new_signals = record_signals(
        repo,
        run_id,
        merged.candidates,
        rules.signals,
        now_ms=record.started_ms,
        entries=tracking.entries,
    )
    repo.save_stage_spells(tracking.spells)
    return run_id, new_signals


def _nothing_collected(
    collectors: Sequence[ExchangeCollector], scans: Sequence[ExchangeScan], started_ms: int
) -> SourcesDownError:
    """各所都判为不可用；采集器攒下的错误只进日志，不留给下一轮。"""

    def down(collector: ExchangeCollector, scan: ExchangeScan) -> DataHealth:
        health = source_health(collector, scan.failure)
        if not health.ok:
            return health
        # 取到全市场之后才断的网：没有整体失败，采集器也还没到连续失败的阈值。
        return source_health(collector, f"{scan.exchange}: 深扫没有一个合约评出分数")

    health = tuple(down(c, s) for c, s in zip(collectors, scans, strict=True))
    swallowed = tuple(e for c in collectors for e in drain_errors(c))
    _log.error(
        "scan_collected_nothing",
        started_ms=started_ms,
        failures=[h.error for h in health],
        collector_errors=len(swallowed),
        first_errors=swallowed[:_MAX_ERRORS_IN_LOG],
        decision="keep_last_board",
    )
    return SourcesDownError(CoreBlock(data_health=health, notices=()))


async def _gather(
    collectors: Sequence[ExchangeCollector],
    repo: SqueezeRepo,
    rules: SqueezeRules,
    clock: Clock,
    backfill_cfg: BackfillConfig,
    budget: ScanBudget,
) -> _Gathered:
    """采集、对照阶段记录、回填；中途主机睡过就从头再来。回填写下的归因是幂等的，作废时不用撤。"""
    by_name: dict[str, ExchangeCollector] = {exchange_of(c): c for c in collectors}
    collect_s, backfill_s = budget.exchange_s, backfill_cfg.budget_s
    whole_s = None if collect_s is None or backfill_s is None else collect_s + backfill_s
    for attempt in attempts(clock):
        started_ms = attempt.started_ms
        past = load_past_prices(repo.archive, [exchange_of(c) for c in collectors], started_ms)
        scans = await collect(collectors, rules, started_ms, budget, past)
        if attempt.void_if_slept("collect", collect_s, collectors):
            continue
        if not any(s.collected for s in scans):
            raise _nothing_collected(collectors, scans, started_ms)
        tracking, merged = _apply_stages(repo, scans, rules, started_ms)
        report = await backfill(repo, by_name, rules.signals, now_ms=started_ms, cfg=backfill_cfg)
        if not attempt.void_if_slept("backfill", whole_s, collectors):
            return _Gathered(started_ms, scans, tracking, merged, report)
    raise ScanInterruptedError(f"连续 {MAX_ATTEMPTS} 次被主机休眠打断，放弃这一轮")


async def run_scan(
    collectors: Sequence[ExchangeCollector],
    repo: SqueezeRepo,
    rules: SqueezeRules,
    clock: Clock,
    backfill_cfg: BackfillConfig,
    *,
    budget: ScanBudget | None = None,
    inputs_interval_s: int = 0,
) -> ScanResult:
    """跑一轮完整扫描并落库，返回 squeeze 与 core 两个块的 payload。

    `inputs_interval_s` 是打分输入最多多久留存一份，0 为不留存；全市场价格每轮都留
    （算同期基准、算 4 小时涨跌用）。

    Raises:
        ValueError: 采集器的 name 不是已知交易所，或同一交易所给了多个采集器。
        SourcesDownError: 没有一个交易所采到数据；什么都没有写，上一轮的榜单还在。
        ScanInterruptedError: 一再被主机休眠打断；除了归因，什么都没有写。
        squeeze.storage.StorageError / sqlalchemy 异常: 数据库不可用（由调度层兜住）。
    """
    if len({exchange_of(c) for c in collectors}) != len(collectors):
        raise ValueError("同一交易所的采集器重复")
    got = await _gather(collectors, repo, rules, clock, backfill_cfg, budget or ScanBudget())

    collector_errors = tuple(e for c in collectors for e in drain_errors(c))
    errors = (*(e for s in got.scans for e in s.errors), *got.backfilled.errors, *collector_errors)
    record = _run_record(got.scans, rules, got.started_ms, clock.now_ms(), errors)
    # 先于信号落库：信号算同期基准要用触发这一轮的价格，两步之间崩溃时宁可多一份用不上的。
    keep_round(repo.archive, got.scans, rules, now_ms=got.started_ms, interval_s=inputs_interval_s)
    run_id, new_signals = _persist(repo, record, got.merged, got.tracking, rules)
    block = _build_block(repo, run_id, record, got.merged, rules, backfill_cfg.give_up_h)
    health = tuple(source_health(c, s.failure) for c, s in zip(collectors, got.scans, strict=True))
    _log.info(
        "scan_finished",
        run_id=run_id,
        duration_ms=block.run.duration_ms,
        candidates=len(got.merged.candidates),
        dual=len(got.merged.dual),
        unpaired=len(got.merged.unpaired),
        stage_entries=len(got.tracking.entries),
        stage_drops_held=len(got.tracking.held),
        new_signals=len(new_signals),
        backfilled=got.backfilled.filled,
        backfill_skipped=got.backfilled.skipped,
        perf_rows=len(block.stage_perf),
        errors=len(errors),
    )
    return ScanResult(
        squeeze=block,
        core=CoreBlock(data_health=health, notices=()),
        scored=tuple(s.exchange for s in got.scans if s.candidates),
    )
