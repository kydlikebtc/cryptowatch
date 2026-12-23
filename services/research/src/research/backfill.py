"""长历史回补与覆盖情况（P4 规格 2.4 / 4.2）。

续传规则见 `research._backfill_loop`；各来源的接口、限额与核实情况见
`research/collectors/README.md`。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final

from common.logging import get_logger
from research._backfill_loop import Filled, fill
from research._status import log_coverage
from research.collectors import (
    binance_hist,
    bitview_hist,
    bybit_hist,
    coinbase_hist,
    deribit_hist,
    hl_hist,
    okx_hist,
    stable_hist,
)
from research.collectors.base import HistorySource, SeriesKey
from research.commands import BackfillArgs, CommandContext, StatusArgs
from research.config import Settings
from research.errors import BackfillError
from research.storage.engine import open_store
from research.storage.series import SeriesRepo

__all__ = [
    "BackfillReport",
    "backfill_series",
    "build_sources",
    "exit_code_of",
    "run_backfill",
    "run_status",
]

_log = get_logger(__name__)
_ALL: Final = "all"
_BUILDERS: Final[tuple[Callable[[Settings], HistorySource], ...]] = (
    binance_hist.build,
    bybit_hist.build,
    okx_hist.build,
    coinbase_hist.build,
    deribit_hist.build,
    stable_hist.build,
    bitview_hist.build,
    hl_hist.build,
)
"""执行顺序；Hyperliquid 限速最严、要跑约一小时，放最后。"""


@dataclass(frozen=True, slots=True)
class BackfillReport:
    """一条序列一次回补的结果。

    Attributes:
        source / series: 来源名与 `SeriesKey.key`。
        rows: 本次写入的行数。
        pages: 本次请求的页数。
        from_ms / to_ms: 本次实际覆盖的区间；一页都没取到时 `to_ms = from_ms`。
        error: 中途失败的原因；成功为 None。失败前已取到的页照常落库，游标停在最后一页。
    """

    source: str
    series: str
    rows: int
    pages: int
    from_ms: int
    to_ms: int
    error: str | None


def build_sources(settings: Settings) -> tuple[HistorySource, ...]:
    """按配置（代理、速率占比）构造全部来源，顺序即执行顺序。"""
    return tuple(build(settings) for build in _BUILDERS)


def _report(source: str, series: SeriesKey, done: Filled) -> BackfillReport:
    return BackfillReport(
        source, series.key, done.rows, done.pages, done.from_ms, done.to_ms, done.error
    )


async def backfill_series(
    source: HistorySource,
    series: SeriesKey,
    repo: SeriesRepo,
    *,
    symbol: str,
    from_ms: int,
    to_ms: int,
    now_ms: int,
) -> BackfillReport:
    """回补一条序列：从 max(游标, `from_ms`) 翻到 `to_ms`，每页先写数据再推进游标。

    `from_ms` 早于已补区间的起点时退回 `from_ms` 重走，否则更早的那段永远补不上。

    不抛采集异常：失败写进 `BackfillReport.error`，由调用方决定要不要继续同来源的其余序列
    （限流 / 封禁类失败必须停掉整个来源）。
    """
    done = await fill(
        source, series, repo, symbol=symbol, from_ms=from_ms, to_ms=to_ms, now_ms=now_ms
    )
    return _report(source.name, series, done)


async def _run_source(
    source: HistorySource, repo: SeriesRepo, *, symbol: str, from_ms: int, to_ms: int, now_ms: int
) -> tuple[BackfillReport, ...]:
    """依次回补一个来源的全部序列；被限流 / 封禁时其余序列不再尝试。"""
    reports: list[BackfillReport] = []
    planned = source.series(symbol)
    for index, series in enumerate(planned):
        done = await fill(
            source, series, repo, symbol=symbol, from_ms=from_ms, to_ms=to_ms, now_ms=now_ms
        )
        reports.append(_report(source.name, series, done))
        if done.blocked:
            _log.error("backfill_source_stopped", source=source.name,
                       skipped=[item.key for item in planned[index + 1:]])  # fmt: skip
            break
    return tuple(reports)


def _chosen(sources: Sequence[HistorySource], name: str) -> tuple[HistorySource, ...]:
    if name == _ALL:
        return tuple(sources)
    chosen = tuple(source for source in sources if source.name == name)
    if not chosen:
        known = "、".join(source.name for source in sources)
        raise BackfillError(f"没有名为 {name!r} 的来源，可选: {known}、{_ALL}")
    return chosen


async def _backfill(
    settings: Settings, args: BackfillArgs, repo: SeriesRepo, now_ms: int
) -> tuple[BackfillReport, ...]:
    sources = build_sources(settings)
    to_ms = now_ms if args.to_ms is None else args.to_ms
    try:
        reports: list[BackfillReport] = []
        for source in _chosen(sources, args.source):
            reports.extend(
                await _run_source(
                    source, repo, symbol=settings.symbol, from_ms=args.from_ms, to_ms=to_ms,
                    now_ms=now_ms,
                )
            )  # fmt: skip
        return tuple(reports)
    finally:
        for source in sources:
            await source.aclose()


def run_backfill(ctx: CommandContext, args: BackfillArgs) -> int:
    """`backfill` 命令。来源之间互不影响；任何一条序列失败时退出码为 1，已写入的数据保留。

    Raises:
        BackfillError: 来源名不存在。
    """
    # httpx 每个请求打一条 INFO，长回补有几千个请求；进度由 `backfill_progress` 报。
    logging.getLogger("httpx").setLevel(logging.WARNING)
    store = open_store(ctx.settings.db_url)
    try:
        reports = asyncio.run(_backfill(ctx.settings, args, store.series, ctx.clock.now_ms()))
    finally:
        store.close()
    failed = [report.series for report in reports if report.error is not None]
    _log.info("backfill_finished", series=len(reports), rows=sum(r.rows for r in reports),
              pages=sum(r.pages for r in reports), failed=failed)  # fmt: skip
    return exit_code_of(reports)


def run_status(ctx: CommandContext, args: StatusArgs) -> int:
    """`status` 命令：每条序列打一条结构化日志（见 `SeriesCoverage`），不联网。"""
    store = open_store(ctx.settings.db_url)
    try:
        log_coverage(store, ctx.settings.symbol, ctx.clock.now_ms())
    finally:
        store.close()
    return 0


def exit_code_of(reports: Sequence[BackfillReport]) -> int:
    """按结果给出退出码：全部成功 0，否则 1。"""
    return int(any(report.error is not None for report in reports))
