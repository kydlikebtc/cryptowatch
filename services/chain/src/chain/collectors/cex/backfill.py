"""CEX 历史回补（规格 3.3）：可中断、可续传、幂等。

每个序列按「一页请求」的大小切成对齐网格的分片，从新到旧逐片处理：库里该片的点已齐就跳过，
否则整片重拉并覆盖写入。进度就是库里的数据本身，不另存游标，所以中断后重跑只会请求没补齐的片。

失败隔离：场所之间并发、互不影响；同一场所内的序列依次进行，单个分片失败只跳过该片，连续
失败 `MAX_CONSECUTIVE_FAILURES` 次放弃该序列，其余序列照常。

不负责的事：最近一个周期边界上的点（刚发布，可能还会修正）由常驻采集取；交易所自己缺的点补不出来，
计入 `missing`，下次运行会再问一遍。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Final, Literal

from chain.collectors.cex.grid import STEP_MS, floor_to
from chain.domain import CexVenue, DataRes, RatioKind
from chain.ports import CexCollector, CexStore, OiHistorySource, RatioSource, TakerVolumeSource
from common.clock import Clock
from common.logging import get_logger

__all__ = [
    "DEFAULT_PLAN",
    "MAX_CONSECUTIVE_FAILURES",
    "BackfillReport",
    "SeriesPlan",
    "SeriesReport",
    "chunk_windows",
    "run_cex_backfill",
]

_log = get_logger(__name__)
_DAY_MS: Final = 86_400_000
_EDGE_STEPS: Final = 6
"""窗口起点离接口保留期的边界留几个点：回补途中边界还在前移，算进去就永远补不齐。"""
_ERROR_CHARS: Final = 300
_RATIO_KINDS: Final[tuple[RatioKind, ...]] = ("top_position", "top_account", "all_account")
MAX_CONSECUTIVE_FAILURES: Final = 3

Metric = Literal["oi", "ratio", "taker"]


@dataclass(frozen=True, slots=True)
class SeriesPlan:
    """一类序列的回补范围。

    Attributes:
        metric: "ratio" 会按该所支持的口径展开成多个序列。
        days: 回看天数，不超过接口的保留期。
        chunk: 每个分片多少个点，等于该接口的一页。
    """

    metric: Metric
    res: DataRes
    days: int
    chunk: int


DEFAULT_PLAN: Final[Mapping[CexVenue, tuple[SeriesPlan, ...]]] = MappingProxyType(
    {
        "binance": (SeriesPlan("oi", "5m", 30, 500), SeriesPlan("ratio", "5m", 30, 500)),
        "bybit": (SeriesPlan("oi", "5m", 30, 200), SeriesPlan("ratio", "5m", 30, 500)),
        "okx": (
            SeriesPlan("oi", "1h", 60, 100),
            SeriesPlan("oi", "5m", 5, 100),
            SeriesPlan("ratio", "1h", 60, 100),
            SeriesPlan("ratio", "5m", 5, 100),
            SeriesPlan("taker", "1h", 30, 100),
        ),
    }
)
"""规格 3.3 的回补范围。"""


@dataclass(frozen=True, slots=True)
class SeriesReport:
    """一个序列的结果。

    Attributes:
        name: 如 "okx.ratio.top_position.1h"。
        failed: 失败与因放弃而没处理的分片数。
        missing: 请求成功但交易所没给的点数。
    """

    name: str
    chunks: int
    skipped: int = 0
    fetched: int = 0
    failed: int = 0
    points: int = 0
    missing: int = 0
    stopped: bool = False

    @property
    def complete(self) -> bool:
        """全部分片都处理过且没有失败。"""
        return not self.stopped and self.failed == 0


@dataclass(frozen=True, slots=True)
class BackfillReport:
    """一次回补的结果。"""

    series: tuple[SeriesReport, ...]

    @property
    def complete(self) -> bool:
        """每个序列都完成。"""
        return all(item.complete for item in self.series)

    @property
    def points(self) -> int:
        """写入的点数。"""
        return sum(item.points for item in self.series)

    @property
    def failed(self) -> int:
        """失败的分片数。"""
        return sum(item.failed for item in self.series)


@dataclass(frozen=True, slots=True)
class _Series:
    """一个可执行的序列：数库里有多少点、拉一段并写库（返回写入的点数）。"""

    name: str
    plan: SeriesPlan
    count: Callable[[int, int], int]
    pull: Callable[[int, int], Awaitable[int]]


def chunk_windows(start_ms: int, end_ms: int, chunk_ms: int) -> tuple[tuple[int, int], ...]:
    """把 `[start_ms, end_ms)` 按 `chunk_ms` 的整数倍边界切片，**从新到旧**。"""
    windows: list[tuple[int, int]] = []
    hi = end_ms
    while hi > start_ms:
        lo = max(floor_to(hi - 1, chunk_ms), start_ms)
        windows.append((lo, hi))
        hi = lo
    return tuple(windows)


async def run_cex_backfill(
    collectors: Sequence[CexCollector],
    store: CexStore,
    symbol: str,
    *,
    clock: Clock,
    stop: asyncio.Event | None = None,
    plan: Mapping[CexVenue, Sequence[SeriesPlan]] = DEFAULT_PLAN,
) -> BackfillReport:
    """按 `plan` 回补全部场所；除任务被取消外不抛异常，结果看返回值与日志。

    Args:
        stop: 置位后在分片之间停下；已写入的保留，下次接着补。
    """
    now_ms = clock.now_ms()
    per_venue = [
        [s for item in plan.get(c.venue, ()) for s in _series(c, store, symbol, item)]
        for c in collectors
    ]
    _log.info("cex_backfill_started", symbol=symbol, series=sum(len(v) for v in per_venue))
    results = await asyncio.gather(*(_run_venue(series, now_ms, stop) for series in per_venue))
    report = BackfillReport(tuple(item for venue in results for item in venue))
    _log.info(
        "cex_backfill_done",
        symbol=symbol,
        complete=report.complete,
        points=report.points,
        failed=report.failed,
        incomplete=[item.name for item in report.series if not item.complete],
    )
    return report


async def _run_venue(
    series: Sequence[_Series], now_ms: int, stop: asyncio.Event | None
) -> list[SeriesReport]:
    return [await _run_series(item, now_ms, stop) for item in series]


async def _run_series(series: _Series, now_ms: int, stop: asyncio.Event | None) -> SeriesReport:
    step_ms = STEP_MS[series.plan.res]
    end_ms = floor_to(now_ms, step_ms)
    start_ms = end_ms - series.plan.days * _DAY_MS + _EDGE_STEPS * step_ms
    windows = chunk_windows(start_ms, end_ms, series.plan.chunk * step_ms)
    report = SeriesReport(series.name, chunks=len(windows))
    consecutive = 0
    for index, (lo, hi) in enumerate(windows):
        if stop is not None and stop.is_set():
            report = replace(report, stopped=True)
            break
        after = await _run_chunk(series, report, lo, hi, step_ms)
        consecutive = consecutive + 1 if after.failed > report.failed else 0
        report = after
        if consecutive >= MAX_CONSECUTIVE_FAILURES:
            remaining = len(windows) - index - 1
            _log.error("cex_backfill_series_abandoned", series=series.name, remaining=remaining)
            report = replace(report, failed=report.failed + remaining)
            break
    _log.info(
        "cex_backfill_series_done",
        series=series.name,
        chunks=report.chunks,
        skipped=report.skipped,
        fetched=report.fetched,
        failed=report.failed,
        points=report.points,
        missing=report.missing,
        stopped=report.stopped,
    )
    return report


async def _run_chunk(
    series: _Series, report: SeriesReport, lo: int, hi: int, step_ms: int
) -> SeriesReport:
    """处理一个分片，返回更新后的结果；任何失败（含读写库出错）都不外抛。"""
    expected = (hi - lo) // step_ms
    try:
        if series.count(lo, hi) >= expected:
            return replace(report, skipped=report.skipped + 1)
        points = await series.pull(lo, hi)
    except Exception as exc:  # 单个分片失败不影响其余分片
        _log.warning(
            "cex_backfill_chunk_failed",
            series=series.name,
            start_ms=lo,
            end_ms=hi,
            error=type(exc).__name__,
            detail=str(exc)[:_ERROR_CHARS],
        )
        return replace(report, failed=report.failed + 1)
    missing = max(0, expected - points)
    if missing:
        _log.info(
            "cex_backfill_chunk_gaps", series=series.name, start_ms=lo, end_ms=hi, missing=missing
        )
    return replace(
        report,
        fetched=report.fetched + 1,
        points=report.points + points,
        missing=report.missing + missing,
    )


# ---------------------------------------------------------------- 序列展开
def _series(
    collector: CexCollector, store: CexStore, symbol: str, plan: SeriesPlan
) -> Iterator[_Series]:
    """一条计划展开成零到多个序列；该所没有的能力直接跳过。"""
    if plan.metric == "oi" and isinstance(collector, OiHistorySource):
        yield _oi_series(collector.venue, collector, store, symbol, plan)
    elif plan.metric == "ratio" and isinstance(collector, RatioSource):
        for kind in _RATIO_KINDS:
            if kind in collector.ratio_kinds:
                yield _ratio_series(collector.venue, collector, store, symbol, plan, kind)
    elif plan.metric == "taker" and isinstance(collector, TakerVolumeSource):
        yield _taker_series(collector.venue, collector, store, symbol, plan)


def _oi_series(
    venue: CexVenue, source: OiHistorySource, store: CexStore, symbol: str, plan: SeriesPlan
) -> _Series:
    async def pull(lo: int, hi: int) -> int:
        points = await source.fetch_oi_history(symbol, lo, hi, plan.res)
        store.upsert_oi(points)
        return len(points)

    return _Series(
        f"{venue}.oi.{plan.res}",
        plan,
        lambda lo, hi: len(store.oi_points(venue, symbol, plan.res, lo, hi)),
        pull,
    )


def _ratio_series(
    venue: CexVenue,
    source: RatioSource,
    store: CexStore,
    symbol: str,
    plan: SeriesPlan,
    kind: RatioKind,
) -> _Series:
    async def pull(lo: int, hi: int) -> int:
        points = await source.fetch_ratios(symbol, kind, lo, hi, plan.res)
        store.upsert_ratios(points)
        return len(points)

    return _Series(
        f"{venue}.ratio.{kind}.{plan.res}",
        plan,
        lambda lo, hi: len(store.ratio_points(venue, symbol, kind, plan.res, lo, hi)),
        pull,
    )


def _taker_series(
    venue: CexVenue, source: TakerVolumeSource, store: CexStore, symbol: str, plan: SeriesPlan
) -> _Series:
    async def pull(lo: int, hi: int) -> int:
        points = await source.fetch_taker(symbol, lo, hi, plan.res)
        store.upsert_taker(points)
        return len(points)

    return _Series(
        f"{venue}.taker.{plan.res}",
        plan,
        lambda lo, hi: len(store.taker_points(venue, symbol, plan.res, lo, hi)),
        pull,
    )
