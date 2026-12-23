"""一轮扫描的编排（规格 4.2–4.4）：采集 → 粗筛 → 深扫 → 评分 → 合并 → 落库 → 信号 → 回填 → 组块。

只依赖 `ExchangeCollector` 协议；一个交易所整体失败、单个标的缺数据都不会中断整轮，
而是记日志并写进 `run.errors`。
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, cast, get_args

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
from squeeze.attribution import BackfillConfig, backfill
from squeeze.candidate import build_candidate
from squeeze.domain import DeepRow, ExchangeCollector, MarketRow
from squeeze.merge import MergeResult, merge_dual
from squeeze.prescreen import select_for_deep
from squeeze.signals import record_signals, to_signal_row
from squeeze.stats import stage_stats
from squeeze.storage import RunRecord, SqueezeRepo

_log = get_logger(__name__)
_EXCHANGES: Final[tuple[str, ...]] = get_args(Exchange)
_DAY_MS: Final = 86_400_000
_MAX_IDS_IN_ERROR: Final = 5
_MAX_ERROR_CHARS: Final = 200
_MAX_COLLECTOR_ERRORS: Final = 20  # 每所并入 run.errors 的采集器错误条数上限，其余只留在日志里


@dataclass(frozen=True, slots=True)
class ExchangeScan:
    """一个交易所本轮的结果。"""

    exchange: Exchange
    universe: int = 0
    candidates: tuple[SqueezeCandidate, ...] = ()
    errors: tuple[str, ...] = ()
    failure: str | None = None
    """该所本轮整体失败（全市场 / 深扫失败或超时）的原因；非空时数据源健康强制判为不可用。"""


@dataclass(frozen=True, slots=True)
class ScanBudget:
    """一轮扫描的时间预算（秒）；None 表示不限。"""

    exchange_s: float | None = None
    """单个交易所「全市场 + 现货清单 + 深扫」的上限；超时只丢这一所本轮的结果。"""

    def __post_init__(self) -> None:
        if self.exchange_s is not None and self.exchange_s <= 0:
            raise ValueError(f"exchange_s 必须为正: {self.exchange_s}")


@dataclass(frozen=True, slots=True)
class ScanResult:
    """一轮扫描的产出：两个块的 payload。"""

    squeeze: SqueezeBlock
    core: CoreBlock


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:_MAX_ERROR_CHARS]


def _exchange_of(collector: ExchangeCollector) -> Exchange:
    if collector.name not in _EXCHANGES:
        raise ValueError(f"未知的交易所: {collector.name!r}（支持: {', '.join(_EXCHANGES)}）")
    return cast("Exchange", collector.name)


async def _spot_bases(collector: ExchangeCollector) -> tuple[frozenset[str] | None, str | None]:
    """现货 base 清单；失败时返回 (None, 错误描述)。"""
    try:
        return await collector.fetch_spot_bases(), None
    except Exception as exc:
        _log.exception("spot_bases_failed", exchange=collector.name)
        return None, f"{collector.name}: 现货清单获取失败，本轮按有现货处理（{_describe(exc)}）"


def _score_rows(
    picked: Sequence[MarketRow],
    deep_rows: Sequence[DeepRow],
    spot: frozenset[str] | None,
    rules: SqueezeRules,
    now_ms: int,
) -> tuple[tuple[SqueezeCandidate, ...], tuple[str, ...]]:
    """给深扫回来的合约评分；缺行或评分失败的合约记入错误。"""
    deep_by_id = {d.inst_id: d for d in deep_rows}
    candidates: list[SqueezeCandidate] = []
    failed: list[str] = []
    for market in picked:
        deep = deep_by_id.get(market.inst_id)
        if deep is None:
            failed.append(market.inst_id)
            continue
        has_spot = True if spot is None else market.sym in spot
        try:
            candidates.append(build_candidate(market, deep, has_spot, rules, updated_ms=now_ms))
        except ValueError:  # 含 pydantic.ValidationError：脏数据只丢这一个合约
            _log.exception(
                "candidate_build_failed", exchange=market.exchange, inst_id=market.inst_id
            )
            failed.append(market.inst_id)
    if not failed:
        return tuple(candidates), ()
    exchange = picked[0].exchange
    shown = ", ".join(failed[:_MAX_IDS_IN_ERROR])
    more = "" if len(failed) <= _MAX_IDS_IN_ERROR else f" 等 {len(failed)} 个"
    _log.warning("deep_rows_missing", exchange=exchange, count=len(failed), inst_ids=failed)
    return tuple(candidates), (f"{exchange}: 深扫缺失或数据异常，已跳过 {shown}{more}",)


async def scan_exchange(
    collector: ExchangeCollector, rules: SqueezeRules, now_ms: int
) -> ExchangeScan:
    """扫描一个交易所；任何失败都转成 `errors`，不抛异常。"""
    exchange = _exchange_of(collector)
    try:
        universe = await collector.fetch_universe()
    except Exception as exc:
        _log.exception("universe_failed", exchange=exchange)
        failure = f"{exchange}: 全市场行情获取失败（{_describe(exc)}）"
        return ExchangeScan(exchange, errors=(failure,), failure=failure)
    if not universe:
        # 一个 USDT 永续都没有：不是「没有候选」，而是响应结构变了或被整体过滤掉了。
        _log.error("universe_empty", exchange=exchange)
        failure = f"{exchange}: 全市场行情为空（响应结构可能已变化）"
        return ExchangeScan(exchange, errors=(failure,), failure=failure)
    spot, spot_error = await _spot_bases(collector)
    errors = [spot_error] if spot_error else []
    # 现货清单缺失时用空集粗筛会让所有合约都以「无现货」入围，所以此时关掉该条件。
    prefilter = rules.prefilter
    if spot is None:
        prefilter = prefilter.model_copy(update={"include_no_spot": False})
    picked = select_for_deep(universe, spot or frozenset(), prefilter)
    try:
        deep_rows = await collector.fetch_deep([m.inst_id for m in picked]) if picked else []
    except Exception as exc:
        _log.exception("deep_failed", exchange=exchange, requested=len(picked))
        failure = f"{exchange}: 深扫失败（{_describe(exc)}）"
        return ExchangeScan(
            exchange, universe=len(universe), errors=(*errors, failure), failure=failure
        )
    candidates, score_errors = _score_rows(picked, deep_rows, spot, rules, now_ms)
    _log.info(
        "exchange_scanned",
        exchange=exchange,
        universe=len(universe),
        prescreened=len(picked),
        deep_returned=len(deep_rows),
        scored=len(candidates),
        errors=len(errors) + len(score_errors),
    )
    return ExchangeScan(exchange, len(universe), candidates, (*errors, *score_errors))


async def _scan_within_budget(
    collector: ExchangeCollector, rules: SqueezeRules, now_ms: int, budget: ScanBudget
) -> ExchangeScan:
    """给 `scan_exchange` 套上时间预算：一所慢失败不能拖住另一所已经扫完的结果。"""
    if budget.exchange_s is None:
        return await scan_exchange(collector, rules, now_ms)
    try:
        return await asyncio.wait_for(
            scan_exchange(collector, rules, now_ms), timeout=budget.exchange_s
        )
    except TimeoutError:
        exchange = _exchange_of(collector)
        _log.error("exchange_scan_timed_out", exchange=exchange, budget_s=budget.exchange_s)
        failure = f"{exchange}: 本轮扫描超时（预算 {budget.exchange_s:g} 秒），已放弃该所本轮结果"
        return ExchangeScan(exchange, errors=(failure,), failure=failure)


def _drain_errors(collector: ExchangeCollector) -> tuple[str, ...]:
    """取走采集器本轮吞掉的单标的 / 单子项失败摘要（协议之外的 `pop_errors()`，没有就跳过）。"""
    pop = getattr(collector, "pop_errors", None)
    if pop is None:
        return ()
    try:
        raw = tuple(str(item)[:_MAX_ERROR_CHARS] for item in pop())
    except Exception:
        _log.exception("pop_errors_failed", exchange=collector.name)
        return ()
    if len(raw) <= _MAX_COLLECTOR_ERRORS:
        return raw
    rest = len(raw) - _MAX_COLLECTOR_ERRORS
    _log.warning(
        "collector_errors_truncated",
        exchange=collector.name,
        total=len(raw),
        kept=_MAX_COLLECTOR_ERRORS,
    )
    return (
        *raw[:_MAX_COLLECTOR_ERRORS],
        f"{collector.name}: 另有 {rest} 条采集错误未列出（见日志）",
    )


def _health(collector: ExchangeCollector, scan: ExchangeScan) -> DataHealth:
    """采集器自报的健康，叠加本轮结果：该所整体失败时不管自报如何都判为不可用。

    采集器按「请求」统计，看不到 HTTP 之外的失败（响应结构变了、整所超时），
    一轮只失败一两个关键请求时也还没到它的连续失败阈值——但对用户来说这一所本轮就是没数据。
    """
    try:
        h = collector.health()
    except Exception as exc:
        _log.exception("health_failed", exchange=collector.name)
        return DataHealth(
            source=collector.name, ok=False, last_ok_ms=None, latency_ms=None, error=_describe(exc)
        )
    if scan.failure is not None and h.ok:
        _log.warning("health_overridden", source=h.source, failure=scan.failure)
    ok = h.ok and scan.failure is None
    error = None if ok else (scan.failure or h.error)
    return DataHealth(
        source=h.source, ok=ok, last_ok_ms=h.last_ok_ms, latency_ms=h.latency_ms, error=error
    )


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
    repo: SqueezeRepo, run_id: int, record: RunRecord, merged: MergeResult, rules: SqueezeRules
) -> SqueezeBlock:
    """从库里读回最近信号与统计，组装 squeeze 块。"""
    stats_since = record.finished_ms - rules.signals.stats_days * _DAY_MS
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
    return SqueezeBlock(
        run=run,
        rules=rules,
        candidates=merged.candidates,
        dual=merged.dual,
        signals=tuple(to_signal_row(s) for s in repo.recent_signals(rules.signals.max_rows)),
        stage_stats=stage_stats(repo.signals_since(stats_since), rules),
    )


async def run_scan(
    collectors: Sequence[ExchangeCollector],
    repo: SqueezeRepo,
    rules: SqueezeRules,
    clock: Clock,
    backfill_cfg: BackfillConfig,
    *,
    budget: ScanBudget | None = None,
) -> ScanResult:
    """跑一轮完整扫描并落库，返回 squeeze 与 core 两个块的 payload。

    Raises:
        ValueError: 采集器的 name 不是已知交易所，或同一交易所给了多个采集器。
        squeeze.storage.StorageError / sqlalchemy 异常: 数据库不可用（由调度层兜住）。
    """
    by_name: dict[str, ExchangeCollector] = {_exchange_of(c): c for c in collectors}
    if len(by_name) != len(collectors):
        raise ValueError("同一交易所的采集器重复")
    started_ms = clock.now_ms()
    limits = budget or ScanBudget()
    scans = await asyncio.gather(
        *(_scan_within_budget(c, rules, started_ms, limits) for c in collectors)
    )
    merged = merge_dual(_listed([c for s in scans for c in s.candidates], rules), rules)
    report = await backfill(repo, by_name, rules.signals, now_ms=started_ms, cfg=backfill_cfg)

    collector_errors = tuple(e for c in collectors for e in _drain_errors(c))
    errors = (*(e for s in scans for e in s.errors), *report.errors, *collector_errors)
    record = _run_record(scans, rules, started_ms, clock.now_ms(), errors)
    run_id = repo.save_run(record)
    repo.replace_candidates(run_id, merged.candidates)
    new_signals = record_signals(repo, run_id, merged.candidates, rules.signals, now_ms=started_ms)
    block = _build_block(repo, run_id, record, merged, rules)
    core = CoreBlock(
        data_health=tuple(_health(c, s) for c, s in zip(collectors, scans, strict=True)),
        notices=(),
    )
    _log.info(
        "scan_finished",
        run_id=run_id,
        duration_ms=block.run.duration_ms,
        candidates=len(merged.candidates),
        dual=len(merged.dual),
        new_signals=len(new_signals),
        backfilled=report.filled,
        backfill_skipped=report.skipped,
        errors=len(errors),
    )
    return ScanResult(squeeze=block, core=core)
