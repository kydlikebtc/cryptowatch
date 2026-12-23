"""1m K 线回补（规格第 2 节）：按分片补齐最近 N 天，可断点续传。

把 `[now − days, now)` 按 `chunk_min` 对齐切片，从新到旧逐片处理：库里该片条数已齐就跳过，
否则整片重拉并 upsert（幂等）。所以中断后重跑只会拉没补齐的片；重启后已有数据不会重复回补。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace

from common.clock import Clock
from common.logging import get_logger
from market.domain import MarketKind, SourceHealth, Venue
from market.ports import Collector, Klines1mSource, Store
from market.runtime.tuning import DAY_MS, MINUTE_MS, Tuning, floor_minute

__all__ = ["BackfillKeeper", "BackfillReport", "chunk_windows", "run_backfill"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class BackfillReport:
    """回补结果。`complete` 为 True 表示所有分片都已齐（或本次补齐）。"""

    series: int = 0
    chunks: int = 0
    skipped: int = 0
    fetched: int = 0
    failed: int = 0
    bars: int = 0
    stopped: bool = False

    @property
    def complete(self) -> bool:
        return not self.stopped and self.failed == 0


def chunk_windows(start_ms: int, end_ms: int, chunk_ms: int) -> tuple[tuple[int, int], ...]:
    """把 `[start_ms, end_ms)` 按 `chunk_ms` 的整数倍边界切片，**从新到旧**。"""
    windows: list[tuple[int, int]] = []
    boundary = end_ms - end_ms % chunk_ms
    if boundary == end_ms:
        boundary -= chunk_ms
    hi = end_ms
    while hi > start_ms:
        lo = max(boundary, start_ms)
        windows.append((lo, hi))
        hi, boundary = lo, boundary - chunk_ms
    return tuple(windows)


_Series = tuple[Klines1mSource, Venue, MarketKind]


def _kline_series(collectors: Sequence[Collector]) -> tuple[_Series, ...]:
    return tuple(
        (collector, collector.venue, market)
        for collector in collectors
        if isinstance(collector, Klines1mSource)
        for market in sorted(collector.kline_markets)
    )


class _Backfill:
    def __init__(
        self, store: Store, symbol: str, tuning: Tuning, stop: asyncio.Event | None
    ) -> None:
        self._store = store
        self._symbol = symbol
        self._tuning = tuning
        self._stop = stop
        self.report = BackfillReport()

    def _stopped(self) -> bool:
        return self._stop is not None and self._stop.is_set()

    async def _chunk(
        self, source: Klines1mSource, venue: Venue, market: MarketKind, lo: int, hi: int
    ) -> bool:
        """处理一个分片；返回是否成功（已齐而跳过也算成功）。"""
        expected = (hi - lo) // MINUTE_MS
        try:
            have = self._store.count_bars_1m(venue, market, self._symbol, lo, hi)
            if have >= expected:
                self.report = replace(self.report, skipped=self.report.skipped + 1)
                return True
            bars = await source.fetch_klines_1m(market, self._symbol, lo, hi)
            written = self._store.upsert_bars_1m(bars)
        except Exception as exc:  # 单个分片失败（含读写库出错）不影响其余分片
            _log.warning(
                "backfill_chunk_failed", venue=venue, market=market, start_ms=lo, end_ms=hi,
                error=type(exc).__name__, detail=str(exc)[: self._tuning.error_chars],
            )  # fmt: skip
            self.report = replace(self.report, failed=self.report.failed + 1)
            return False
        self.report = replace(
            self.report, fetched=self.report.fetched + 1, bars=self.report.bars + written
        )
        return True

    async def series(
        self,
        source: Klines1mSource,
        venue: Venue,
        market: MarketKind,
        windows: Sequence[tuple[int, int]],
    ) -> None:
        log = _log.bind(venue=venue, market=market)
        consecutive = 0
        for index, (lo, hi) in enumerate(windows, start=1):
            if self._stopped():
                self.report = replace(self.report, stopped=True)
                log.info("backfill_interrupted", done=index - 1, total=len(windows))
                return
            ok = await self._chunk(source, venue, market, lo, hi)
            consecutive = 0 if ok else consecutive + 1
            self.report = replace(self.report, chunks=self.report.chunks + 1)
            log.info(
                "backfill_progress",
                done=index,
                total=len(windows),
                pct=round(index * 100 / len(windows), 1),
                ok=ok,
                bars_total=self.report.bars,
            )
            if consecutive >= self._tuning.backfill_max_failures:
                remaining = len(windows) - index
                log.error("backfill_series_abandoned", remaining=remaining)
                self.report = replace(self.report, failed=self.report.failed + remaining)
                return


async def run_backfill(
    collectors: Sequence[Collector],
    store: Store,
    symbol: str,
    *,
    days: int,
    clock: Clock,
    tuning: Tuning,
    stop: asyncio.Event | None = None,
) -> BackfillReport:
    """回补所有支持 1m K 线的序列。不抛异常（任务被取消除外），结果看 `BackfillReport`。"""
    end_ms = floor_minute(clock.now_ms())
    windows = chunk_windows(end_ms - days * DAY_MS, end_ms, tuning.backfill_chunk_min * MINUTE_MS)
    series = _kline_series(collectors)
    job = _Backfill(store, symbol, tuning, stop)
    job.report = replace(job.report, series=len(series))
    _log.info("backfill_started", days=days, series=len(series), chunks_per_series=len(windows))
    for source, venue, market in series:
        if job.report.stopped:
            break
        await job.series(source, venue, market, windows)
    report = job.report
    _log.info(
        "backfill_done",
        series=report.series,
        chunks=report.chunks,
        skipped=report.skipped,
        fetched=report.fetched,
        failed=report.failed,
        bars=report.bars,
        stopped=report.stopped,
        complete=report.complete,
    )
    return report


_HEALTH_SOURCE = "market.backfill"


class BackfillKeeper:
    """常驻模式下的回补看护：启动时跑一次，之后每 `interval_s` 重跑，结果进健康。

    只在启动时跑一次的话，启动那一刻网络抖动、某序列被放弃、或运行中出现超过
    `catchup_max_min` 的缺口，都要等到下次重启才补——期间月线成交量分布、30 日基差统计一直
    是 null，而健康里看不到原因。已齐的分片只做一次条数检查，周期性重跑的开销很小。
    """

    def __init__(
        self, run: Callable[[], Awaitable[BackfillReport]], clock: Clock, *, interval_s: float
    ) -> None:
        self._run = run
        self._clock = clock
        self._interval_s = interval_s
        self._error: str | None = None
        self._last_ok_ms: int | None = None
        self._passes = 0

    @property
    def first_pass_done(self) -> bool:
        """启动后的第一遍回补是否已经跑完（成功、没补齐、异常中止都算）。

        重启时离上次停机太久（超过 `catchup_max_min`）的那段缺口只能靠这一遍来填；P2 的状态
        重建要等它跑完再开始，否则重建看不到缺口里的 K 线，而计算器的游标只往前走，之后也补不回来。
        """
        return self._passes > 0

    def health(self) -> tuple[SourceHealth, ...]:
        """最近一次回补没补齐或异常中止时给一条「不可用」的健康条目；正常或还没跑过为空。"""
        if self._error is None:
            return ()
        return (
            SourceHealth(_HEALTH_SOURCE, ok=False, last_ok_ms=self._last_ok_ms, error=self._error),
        )

    async def run_once(self) -> None:
        """跑一次回补并记下结果。不抛异常（任务被取消除外）。"""
        try:
            report = await self._run()
        except Exception as exc:  # 回补出任何问题都不许让看护任务死掉
            _log.exception("backfill_crashed", error=type(exc).__name__)
            self._error = f"回补异常中止：{type(exc).__name__}，稍后自动重试"
            return
        finally:
            self._passes += 1
        if report.complete:
            self._error, self._last_ok_ms = None, self._clock.now_ms()
        elif not report.stopped:
            self._error = f"回补未完成：{report.failed} 个分片失败，稍后自动重试"

    async def run_forever(self, stop: asyncio.Event) -> None:
        """循环到 `stop` 置位：跑一次、等 `interval_s`、再跑。"""
        while not stop.is_set():
            await self.run_once()
            try:
                await asyncio.wait_for(stop.wait(), timeout=self._interval_s)
            except TimeoutError:
                continue
