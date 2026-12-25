"""1m K 线回补（规格第 2 节）：按分片补齐最近 N 天，可断点续传。

把 `[now − days, now)` 按 `chunk_min` 对齐切片，从新到旧逐片处理：库里该片条数已齐就跳过，
否则整片重拉并 upsert（幂等）。所以中断后重跑只会拉没补齐的片；重启后已有数据不会重复回补。

有些分钟交易所自己就没有（撮合维护、K 线缺失）：拉取成功但仍不齐的分片记进 `GapMemory`，
`backfill_gap_retry_h` 小时内不再重拉，否则每小时都白拉一遍。含当前时刻的那一片例外：它还在长。

K 线补到哪里，就拿它核对哪里的成交流桶（见 `market.runtime.bucket_audit`）：漏了成交的改标不完整。
放在回补里做，等着历史的计算与 Coinbase 的成交回补开始时，看到的已经是核对过的数据。

常驻时分两段：近 `backfill_gate_days` 天连同未平仓量历史先补完，等着历史的
计算就可以开始；更早的部分留在后面慢慢补，不耽误出块，要紧的事来了随时让路。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from enum import Enum, auto
from typing import Final

from common.clock import Clock
from common.logging import get_logger
from market.domain import MarketKind, SourceHealth, Venue
from market.ports import Collector, Klines1mSource, Store
from market.ports_p6 import BucketAuditStore
from market.runtime.bucket_audit import SETTLE_MIN, audit_buckets
from market.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS, Tuning, floor_minute

__all__ = ["BackfillKeeper", "BackfillReport", "GapMemory", "chunk_windows", "run_backfill"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class BackfillReport:
    """回补结果。`complete` 为 True 表示没有分片失败、也没被打断（源头就缺的分片不算失败）。

    Attributes:
        skipped: 已齐而跳过的分片。
        incomplete: 本次拉取成功但仍不齐的分片（交易所自己就缺；不含当前时刻所在的那一片）。
        deferred: 不久前刚确认过源头就缺、这次没有重拉的分片。
    """

    series: int = 0
    chunks: int = 0
    skipped: int = 0
    fetched: int = 0
    failed: int = 0
    bars: int = 0
    incomplete: int = 0
    deferred: int = 0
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


_FLOW_ONLY_VENUES: Final[frozenset[Venue]] = frozenset({"binance_coinm"})
"""1m 条只用来给近 24 小时的持仓变化归因的场所：不必补几十天，也不该拖慢首遍回补。"""

_Series = tuple[Klines1mSource, Venue, MarketKind]
_GapKey = tuple[Venue, MarketKind, int]


@dataclass(frozen=True, slots=True)
class _Gap:
    """一个源头就缺的分片：缺几根、何时起可以再试。"""

    missing: int
    retry_ms: int


class GapMemory:
    """记住「拉取成功但仍不齐」的分片，限时内不重拉。只在内存里：重启后各重试一次。

    键用分片的右端：最老一片的左端跟着当前时刻走，每次都不一样。
    """

    def __init__(self) -> None:
        self._gaps: dict[_GapKey, _Gap] = {}

    def is_known(self, key: _GapKey, missing: int, now_ms: int) -> bool:
        """还在限时内，且缺的没有比上次确认时更多（多出来的不是源头的问题，要马上补）。"""
        gap = self._gaps.get(key)
        return gap is not None and now_ms < gap.retry_ms and missing <= gap.missing

    def note(self, key: _GapKey, missing: int, *, now_ms: int, retry_ms: int) -> None:
        """记下一片（重复记则重新计时），顺手丢掉过了期的。"""
        live = {k: gap for k, gap in self._gaps.items() if gap.retry_ms > now_ms}
        self._gaps = {**live, key: _Gap(missing, retry_ms)}


def _kline_series(collectors: Sequence[Collector]) -> tuple[_Series, ...]:
    return tuple(
        (collector, collector.venue, market)
        for collector in collectors
        if isinstance(collector, Klines1mSource)
        for market in sorted(collector.kline_markets)
    )


class _Chunk(Enum):
    """一个分片的处理结果。"""

    READY = auto()
    """已齐，或刚确认过源头就缺：没有请求交易所。"""
    FETCHED = auto()
    FAILED = auto()


class _Backfill:
    def __init__(
        self, store: Store, symbol: str, clock: Clock, tuning: Tuning, gaps: GapMemory,
        stop: Callable[[], bool], end_ms: int,
    ) -> None:  # fmt: skip
        self._store = store
        self._symbol = symbol
        self._clock = clock
        self._tuning = tuning
        self._gaps = gaps
        self._stop = stop
        self._end_ms = end_ms
        self.report = BackfillReport()

    def _missing(self, venue: Venue, market: MarketKind, lo: int, hi: int) -> int:
        have = self._store.count_bars_1m(venue, market, self._symbol, lo, hi)
        return (hi - lo) // MINUTE_MS - have

    def _is_ready(
        self, venue: Venue, market: MarketKind, lo: int, hi: int, *, current: bool
    ) -> bool:
        """这一片不用请求交易所：已齐，或刚确认过源头就缺。"""
        missing = self._missing(venue, market, lo, hi)
        if missing <= 0:
            self.report = replace(self.report, skipped=self.report.skipped + 1)
            return True
        if current or not self._gaps.is_known((venue, market, hi), missing, self._clock.now_ms()):
            return False
        self.report = replace(self.report, deferred=self.report.deferred + 1)
        return True

    def _note_gap(self, venue: Venue, market: MarketKind, lo: int, hi: int) -> None:
        """拉取成功后再数一遍：仍不齐就记住，限时内不重拉。"""
        missing = self._missing(venue, market, lo, hi)
        if missing <= 0:
            return
        now_ms = self._clock.now_ms()
        retry_ms = now_ms + round(self._tuning.backfill_gap_retry_h * HOUR_MS)
        self._gaps.note((venue, market, hi), missing, now_ms=now_ms, retry_ms=retry_ms)
        _log.info(
            "backfill_chunk_incomplete", venue=venue, market=market, start_ms=lo, end_ms=hi,
            missing=missing, retry_h=self._tuning.backfill_gap_retry_h,
        )  # fmt: skip
        self.report = replace(self.report, incomplete=self.report.incomplete + 1)

    async def _chunk(
        self, source: Klines1mSource, venue: Venue, market: MarketKind, lo: int, hi: int,
        *, current: bool,
    ) -> _Chunk:  # fmt: skip
        """处理一个分片。`current` 表示它含当前时刻：不齐是正常的，每次都重拉、不记。"""
        try:
            if self._is_ready(venue, market, lo, hi, current=current):
                return _Chunk.READY
            bars = await source.fetch_klines_1m(market, self._symbol, lo, hi)
            written = self._store.upsert_bars_1m(bars)
            if not current:
                self._note_gap(venue, market, lo, hi)
        except Exception as exc:  # 单个分片失败（含读写库出错）不影响其余分片
            _log.warning(
                "backfill_chunk_failed", venue=venue, market=market, start_ms=lo, end_ms=hi,
                error=type(exc).__name__, detail=str(exc)[: self._tuning.error_chars],
            )  # fmt: skip
            self.report = replace(self.report, failed=self.report.failed + 1)
            return _Chunk.FAILED
        self.report = replace(
            self.report, fetched=self.report.fetched + 1, bars=self.report.bars + written
        )
        return _Chunk.FETCHED

    async def series(
        self,
        source: Klines1mSource,
        venue: Venue,
        market: MarketKind,
        windows: Sequence[tuple[int, int]],
    ) -> None:
        """逐片处理一条序列（`windows` 从新到旧；右端就是现在的那一片含当前时刻）。"""
        log = _log.bind(venue=venue, market=market)
        consecutive = 0
        for index, (lo, hi) in enumerate(windows, start=1):
            if self._stop():
                self.report = replace(self.report, stopped=True)
                log.info("backfill_interrupted", done=index - 1, total=len(windows))
                return
            result = await self._chunk(source, venue, market, lo, hi, current=hi == self._end_ms)
            self.report = replace(self.report, chunks=self.report.chunks + 1)
            if result is _Chunk.READY:
                # 不逐条记日志：每小时一遍，几乎全是这种；总数在 backfill_done
                consecutive = 0
                continue
            ok = result is _Chunk.FETCHED
            consecutive = 0 if ok else consecutive + 1
            log.info(
                "backfill_progress", done=index, total=len(windows),
                pct=round(index * 100 / len(windows), 1), ok=ok, bars_total=self.report.bars,
            )  # fmt: skip
            if consecutive >= self._tuning.backfill_max_failures:
                remaining = len(windows) - index
                log.error("backfill_series_abandoned", remaining=remaining)
                self.report = replace(self.report, failed=self.report.failed + remaining)
                return


def _windows(
    venue: Venue, days: int, older_than_days: int, end_ms: int, tuning: Tuning
) -> tuple[tuple[int, int], ...]:
    """一条序列要处理的分片，从新到旧。

    跨着 `older_than_days` 边界的那一片归更早的一段（近段只做了它的后半截）。
    """
    if venue in _FLOW_ONLY_VENUES:
        days = min(days, tuning.backfill_flow_only_days)
    windows = chunk_windows(end_ms - days * DAY_MS, end_ms, tuning.backfill_chunk_min * MINUTE_MS)
    if older_than_days <= 0:
        return windows
    split_ms = end_ms - older_than_days * DAY_MS
    return tuple((lo, hi) for lo, hi in windows if lo < split_ms)


async def _audit(
    store: Store, symbol: str, series: Sequence[_Series], days: int, older_than_days: int,
    end_ms: int, tuning: Tuning,
) -> None:  # fmt: skip
    """核对刚补过的那一段里的成交流桶。出错只记日志：K 线已经补好，下一遍还会再查。"""
    if not isinstance(store, BucketAuditStore):
        return
    for _, venue, market in series:
        windows = _windows(venue, days, older_than_days, end_ms, tuning)
        if not windows:
            continue
        lo, hi = windows[-1][0], min(windows[0][1], end_ms - SETTLE_MIN * MINUTE_MS)
        try:
            await asyncio.to_thread(audit_buckets, store, venue, market, symbol, lo, hi)
        except Exception as exc:
            _log.warning(
                "bucket_audit_failed", venue=venue, market=market, error=type(exc).__name__,
                detail=str(exc)[: tuning.error_chars],
            )  # fmt: skip


async def run_backfill(
    collectors: Sequence[Collector],
    store: Store,
    symbol: str,
    *,
    days: int,
    clock: Clock,
    tuning: Tuning,
    stop: asyncio.Event | None = None,
    gaps: GapMemory | None = None,
    older_than_days: int = 0,
    give_way: Callable[[], bool] = lambda: False,
) -> BackfillReport:
    """回补所有支持 1m K 线的序列，再核对同一段的成交流桶。不抛异常（取消除外），看返回值。

    Args:
        gaps: 已知源头就缺的分片；周期性重跑时传同一个，免得每次都白拉。不传就全部重试。
        older_than_days: 只补比这更早的部分；0 为全部。
        give_way: 每片之前问一次，True 就停下（已补的都在库里，下次接着来）。
    """
    end_ms = floor_minute(clock.now_ms())
    series = _kline_series(collectors)
    job = _Backfill(
        store, symbol, clock, tuning, gaps or GapMemory(),
        lambda: (stop is not None and stop.is_set()) or give_way(), end_ms,
    )  # fmt: skip
    job.report = replace(job.report, series=len(series))
    _log.info("backfill_started", days=days, older_than_days=older_than_days, series=len(series))
    for source, venue, market in series:
        if job.report.stopped:
            break
        windows = _windows(venue, days, older_than_days, end_ms, tuning)
        await job.series(source, venue, market, windows)
    report = job.report
    if not report.stopped:
        await _audit(store, symbol, series, days, older_than_days, end_ms, tuning)
    _log.info(
        "backfill_done",
        series=report.series,
        chunks=report.chunks,
        skipped=report.skipped,
        fetched=report.fetched,
        failed=report.failed,
        bars=report.bars,
        incomplete=report.incomplete,
        deferred=report.deferred,
        stopped=report.stopped,
        complete=report.complete,
    )
    return report


_HEALTH_SOURCE = "market.backfill"
_MAX_DOUBLINGS = 30
"""重试间隔最多翻倍这么多次（早就超过封顶了）：不设上限，一直失败几十天后会大到算不出来。"""


class _PassStoppedError(Exception):
    """正在停机，或者让路给要求的那一遍，这一遍回补没跑完。"""


class BackfillKeeper:
    """常驻模式下的回补看护：启动时跑一次，之后每 `interval_s` 重跑，结果进健康。

    只在启动时跑一次的话，启动那一刻网络抖动、某序列被放弃、或运行中出现超过
    `catchup_max_min` 的缺口，都要等到下次重启才补——期间月线成交量分布、30 日基差统计一直
    是 null，而健康里看不到原因。已齐的分片只做一次条数检查，周期性重跑的开销很小。

    没补齐时不等满 `interval_s`：先隔 `retry_s` 再试，之后每次翻倍，封顶 `interval_s`；补齐后恢复
    原间隔。中继几分钟后就把「没补齐」当数据源中断告警，而最常见的原因只是睡醒那一刻网络还没通。
    一直不行的分片很快就退回原来的节奏，不会被连着打。

    每一遍先补 1m K 线，再补未平仓量历史（`oi_history`，见 `market.runtime.oi_seed`），到这里就算
    跟上了（`caught_up`）；最后补更早的历史（`older`），它再久也没有谁在等。
    """

    def __init__(
        self,
        run: Callable[[], Awaitable[BackfillReport]],
        clock: Clock,
        *,
        interval_s: float,
        retry_s: float = 60.0,
        oi_history: Callable[[], Awaitable[Sequence[str]]] | None = None,
        older: Callable[[], Awaitable[BackfillReport]] | None = None,
    ) -> None:
        """
        Args:
            run: 补一遍 1m K 线；应当在 `overtaken` 变成 True 时让路。
            interval_s: 补齐之后隔多久再跑一遍。
            retry_s: 没补齐时第一次重试隔多久。
            oi_history: 补一遍未平仓量历史，返回没补上的场所；None 表示不补。
            older: 补更早的 1m K 线；应当在 `caught_up` 变成 False 时让路。None 表示没有这一段。
        """
        self._run = run
        self._oi_history = oi_history
        self._older = older
        self._clock = clock
        self._interval_s, self._retry_s = interval_s, retry_s
        self._error: str | None = None
        self._last_ok_ms: int | None = None
        self._asked, self._served = 1, 0  # 要求过几遍（启动时就欠第一遍）、做到了第几遍
        self._extra = False  # 正在跑的这一遍是不是自己加跑的（到点重跑、失败重试），没有谁在等
        self._failures = 0  # 连续几遍没补齐
        self._wake = asyncio.Event()

    @property
    def caught_up(self) -> bool:
        """启动后的第一遍、以及 `rerun` 要求的那一遍，是否都跑完了（成功、没补齐、异常中止都算）。

        重启时离上次停机太久（超过 `catchup_max_min`）的那段缺口、以及停机期间的未平仓量只能靠
        这一遍来填；P2 的状态准备要等它跑完再开始，否则看不到缺口里的数据，而计算器的游标只往前
        走，之后也补不回来。
        """
        return self._served >= self._asked

    @property
    def overtaken(self) -> bool:
        """自己加跑的那一遍跑到一半，又有人要求重跑：该停下让路，不然等着的人要多等一整遍。

        有人在等的那一遍（启动后的第一遍、`rerun` 要求的）不让：让了只会从头再来，更晚跑完。
        """
        return self._extra and not self.caught_up

    @property
    def next_in_s(self) -> float:
        """最近一遍之后隔多少秒再跑：补齐了是 `interval_s`，没补齐从 `retry_s` 起逐次翻倍。"""
        if self._failures == 0:
            return self._interval_s
        doublings = min(self._failures - 1, _MAX_DOUBLINGS)
        return min(self._interval_s, self._retry_s * 2.0**doublings)

    def rerun(self) -> None:
        """要求立刻再跑一遍（主机休眠醒来、网络恢复），不等它跑完；做没做完看 `caught_up`。

        正在跑的那一遍不算，跑完接着跑。
        """
        self._asked += 1
        self._wake.set()
        _log.info("backfill_rerun_requested", asked=self._asked, served=self._served)

    def health(self) -> tuple[SourceHealth, ...]:
        """最近一次回补没补齐或异常中止时给一条「不可用」的健康条目；正常或还没跑过为空。"""
        if self._error is None:
            return ()
        return (
            SourceHealth(_HEALTH_SOURCE, ok=False, last_ok_ms=self._last_ok_ms, error=self._error),
        )

    async def _bars_problem(self) -> str | None:
        """补 K 线；返回问题说明，没有问题为 None。

        Raises:
            _PassStoppedError: 正在停机或让路，这一遍没跑完。
        """
        try:
            report = await self._run()
        except Exception as exc:  # 回补出任何问题都不许让看护任务死掉
            _log.exception("backfill_crashed", error=type(exc).__name__)
            return f"回补异常中止：{type(exc).__name__}"
        if report.stopped:
            raise _PassStoppedError
        return None if report.complete else f"回补未完成：{report.failed} 个分片失败"

    async def _oi_problem(self) -> str | None:
        if self._oi_history is None:
            return None
        try:
            failed = await self._oi_history()
        except Exception as exc:
            _log.exception("oi_history_crashed", error=type(exc).__name__)
            return f"未平仓量历史回补异常中止：{type(exc).__name__}"
        return f"未平仓量历史没补上：{'、'.join(failed)}" if failed else None

    async def _older_problem(self) -> str | None:
        """补更早的历史；中途让路不算问题，下一遍接着补。"""
        if self._older is None:
            return None
        try:
            report = await self._older()
        except Exception as exc:
            _log.exception("backfill_older_crashed", error=type(exc).__name__)
            return f"更早的历史回补异常中止：{type(exc).__name__}"
        if report.stopped or report.complete:
            return None
        return f"更早的历史回补未完成：{report.failed} 个分片失败"

    def _conclude(self, problems: Sequence[str | None]) -> None:
        found = [problem for problem in problems if problem is not None]
        if found:
            self._error = f"{'；'.join(found)}，稍后自动重试"
        else:
            self._error, self._last_ok_ms = None, self._clock.now_ms()

    def _start(self, asked: int) -> None:
        """记下这一遍有没有人在等；有人要求的那一遍，失败次数从头数。

        叫醒说明刚睡醒或网络刚恢复：睡着时攒下的次数说明不了现在，沿用的话这一遍再没补齐，要等
        很久才试下一次。要求来自断档，本来就少，所以不会让一直不行的分片被连着打。
        """
        self._extra = asked == self._served
        if not self._extra:
            self._failures = 0

    def _count(self) -> None:
        """这一遍连同更早的历史都有了结论：数一数连续几遍没补齐，写明多久后再试。"""
        if self._error is None:
            self._failures = 0
            return
        self._failures += 1
        _log.warning(
            "backfill_incomplete", failures=self._failures, retry_in_s=self.next_in_s,
            interval_s=self._interval_s, extra=self._extra, last_ok_ms=self._last_ok_ms,
            error=self._error,
        )  # fmt: skip

    async def run_once(self) -> None:
        """跑一次回补并记下结果。不抛异常（任务被取消除外）。"""
        asked = self._asked
        self._start(asked)
        try:
            problems = (await self._bars_problem(), await self._oi_problem())
        except _PassStoppedError:  # 没跑完说明不了什么，保留上一遍的结论与失败次数
            _log.info("backfill_pass_stopped", overtaken=self.overtaken, failures=self._failures)
            return
        finally:
            self._served = asked
        self._conclude(problems)
        older = await self._older_problem()
        if older is not None:
            self._conclude((*problems, older))
        self._count()

    async def run_forever(self, stop: asyncio.Event) -> None:
        """循环到 `stop` 置位：跑一次、等 `next_in_s`（被 `rerun` 叫醒就不等了）、再跑。"""
        while not stop.is_set():
            self._wake.clear()
            await self.run_once()
            waits = [asyncio.ensure_future(event.wait()) for event in (stop, self._wake)]
            try:
                await asyncio.wait(
                    waits, timeout=self.next_in_s, return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                for wait in waits:
                    wait.cancel()
