"""Coinbase 现货主动买卖量的回补：把断线、重启、以及接入之前的分钟补成完整桶。

交易所的 1m K 线不带主动买卖量，只能从逐笔公开成交重算。独立的后台任务，每次只做一批：重新找出
最近的缺口 → 取回那一段的全部成交 → 与附近的实时桶、与 1m K 线各比一次 → 都对得上才写入。
每批开始前都重新找缺口，所以刚发生的断档总排在陈年旧账前面；写入与批次记录在同一个事务里，
随时可以中断，重启后从没补的地方接着来。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum, auto
from typing import Final, Protocol

from common.clock import Clock
from common.logging import get_logger
from market.config import Settings
from market.domain import Bar1m, MarketKind, SourceHealth, TradeBucket, Venue
from market.domain_p6 import FillStatus, TradeFillBatch
from market.ports import Klines1mSource
from market.ports_p6 import BucketAuditStore, TradeFillStore, TradeHistorySource
from market.runtime.bucket_audit import audit_buckets
from market.runtime.sources import Sources
from market.runtime.trade_fill_plan import (
    FillCheck,
    FillPolicy,
    MinuteFlow,
    Window,
    blocked_windows,
    check_flows,
    plan_window,
)
from market.runtime.trade_tape import Tape, TapeError, TapeReader
from market.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS
from netkit import CollectorError, RateLimitedError

__all__ = ["FillStore", "StepResult", "TradeFiller", "build_trade_filler"]

_log = get_logger(__name__)
_MARKET: Final[MarketKind] = "spot"
_HEALTH_SOURCE: Final = "market.trade_fill"
_ERROR_CHARS: Final = 200
_READY_POLL_S: Final = 5.0


class FillStore(TradeFillStore, BucketAuditStore, Protocol):
    """回补用到的读写：缺口与批次之外，还要读 1m 条来比对，发现 K 线存旧了就重写。

    比对时发现附近有漏了成交的桶，也当场改标。
    """

    def bars_1m(
        self, venue: Venue, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[Bar1m, ...]: ...

    def upsert_bars_1m(self, bars: Sequence[Bar1m]) -> int: ...


class StepResult(Enum):
    """做完一步的结果。"""

    IDLE = auto()
    """没有可补的。"""
    FILLED = auto()
    REJECTED = auto()
    """比对不过，整批没写。"""
    SKIPPED = auto()
    """这一段的成交拿不全，先放一放，接着补别的。"""
    FAILED = auto()
    """请求或读写库失败，歇一会儿再试。"""


@dataclass(frozen=True, slots=True)
class _Plan:
    window: Window
    gaps: int


class TradeFiller:
    """一家现货场所的成交回补任务。"""

    def __init__(
        self,
        source: TradeHistorySource,
        store: FillStore,
        symbol: str,
        clock: Clock,
        policy: FillPolicy,
        *,
        ready: Callable[[], bool] = lambda: True,
        poll_s: float = _READY_POLL_S,
    ) -> None:
        """
        Args:
            ready: 为 False 时先等着：启动后要先让 1m K 线补齐，没有 K 线就无从比对。
            poll_s: 等 `ready` 时多久看一次。
        """
        self.policy = policy
        self._source = source
        self._venue = source.venue
        self._store = store
        self._symbol = symbol
        self._clock = clock
        self._ready = ready
        self._poll_s = poll_s
        self._reader = TapeReader(source, symbol, page=policy.page, parallel=policy.parallel)
        self._skipped: tuple[tuple[Window, int], ...] = ()
        self._failures = 0
        self._cooldown_s = 0.0
        self._rejection: str | None = None
        self._outage: str | None = None
        self._last_ok_ms: int | None = None

    def health(self) -> tuple[SourceHealth, ...]:
        """最近一批被拒收、或连续失败时给一条「不可用」；正常为空。"""
        problem = self._outage or self._rejection
        if problem is None:
            return ()
        return (SourceHealth(_HEALTH_SOURCE, ok=False, last_ok_ms=self._last_ok_ms, error=problem),)

    def wait_s(self, result: StepResult) -> float:
        """这一步之后隔多久做下一步。请求节奏由采集器的限速器管，做成了就紧接着做下一批。"""
        if result is StepResult.IDLE:
            return self.policy.idle_s
        return self._cooldown_s if result is StepResult.FAILED else 0.0

    async def run(self, stop: asyncio.Event) -> None:
        """循环到 `stop` 置位。"""
        _log.info("trade_fill_started", venue=self._venue, days=self.policy.days)
        while not stop.is_set():
            wait_s = self.wait_s(await self.step()) if self._ready() else self._poll_s
            try:
                await asyncio.wait_for(stop.wait(), timeout=max(wait_s, 0.001))
            except TimeoutError:
                continue

    async def step(self) -> StepResult:
        """找一批缺口并补上。不抛异常（任务被取消除外）。"""
        try:
            plan = await asyncio.to_thread(self._plan)
            result = StepResult.IDLE if plan is None else await self._fill(plan)
        except Exception as exc:  # 回补出任何问题都不许影响行情主流程
            return self._failed(exc)
        self._failures, self._cooldown_s, self._outage = 0, 0.0, None
        return result

    def _plan(self) -> _Plan | None:
        now_ms = self._clock.now_ms()
        start_ms, end_ms = self.policy.start_ms(now_ms), self.policy.end_ms(now_ms)
        key = (self._venue, _MARKET, self._symbol, start_ms, end_ms)
        gaps = self._store.flow_gap_minutes(*key)
        if not gaps:
            return None
        latest = now_ms + round(self.policy.skip_h * HOUR_MS)  # 再晚就是时钟往回跳过，不认
        self._skipped = tuple(item for item in self._skipped if now_ms < item[1] <= latest)
        blocked = (
            *blocked_windows(self._store.fill_batches(*key), now_ms, self.policy),
            *(window for window, _ in self._skipped),
        )
        window = plan_window(gaps, blocked, self.policy)
        return None if window is None else _Plan(window, len(gaps))

    async def _fill(self, plan: _Plan) -> StepResult:
        window, margin_ms = plan.window, self.policy.margin_min * MINUTE_MS
        lo, hi = window.start_ms - margin_ms, window.end_ms + margin_ms
        try:
            tape = await self._reader.read(lo, hi)
        except TapeError as exc:
            retry_ms = self._clock.now_ms() + round(self.policy.skip_h * HOUR_MS)
            self._skipped = (*self._skipped, (window, retry_ms))
            _log.warning(
                "trade_fill_skipped", venue=self._venue, start_ms=window.start_ms,
                end_ms=window.end_ms, retry_ms=retry_ms, detail=str(exc),
            )  # fmt: skip
            return StepResult.SKIPPED
        check = self._check(tape, window, lo, hi)
        if check.volume_dev_pct > self.policy.max_dev_pct and await self._refresh_bars(lo, hi):
            check = self._check(tape, window, lo, hi)
        result = self._settle(plan, tape, check)
        if check.untrusted:
            self._distrust(check.untrusted, lo, hi)
        return result

    def _distrust(self, minutes: Sequence[int], lo: int, hi: int) -> None:
        """记下对不上 K 线的实时桶；其中漏了成交的改标不完整，下一批就会把它们补上。"""
        _log.warning(
            "trade_fill_untrusted_live", venue=self._venue, minutes=list(minutes),
            reason="标着完整，但与同一分钟的 1m K 线成交量对不上，不拿来比对",
        )  # fmt: skip
        settled_ms = min(hi, self.policy.end_ms(self._clock.now_ms()))
        audit_buckets(self._store, self._venue, _MARKET, self._symbol, lo, settled_ms)

    def _check(self, tape: Tape, window: Window, lo: int, hi: int) -> FillCheck:
        """拿取回的成交与库里的比。取成交要几十秒，所以这时才读库：期间实时流补上的就不必再写。"""
        bars = self._store.bars_1m(self._venue, _MARKET, self._symbol, lo, hi)
        done = tuple(
            Window(batch.start_ms, batch.end_ms)
            for batch in self._store.fill_batches(self._venue, _MARKET, self._symbol, lo, hi)
            if batch.status == "done"
        )
        return check_flows(bars, tape.flows, window, done, self.policy)

    async def _refresh_bars(self, lo: int, hi: int) -> bool:
        """重取这一段的 1m K 线，返回有没有哪根变了。

        交易所出故障的那一两分钟，K 线刚收盘就去取会取到没写全的，库里也就一直是旧的。成交量对不上
        时先排除这种情况，否则好的成交数据会被一根旧 K 线否掉。
        """
        source = self._source
        if not isinstance(source, Klines1mSource):
            return False
        key = (self._venue, _MARKET, self._symbol, lo, hi)
        before = {bar.open_ms: bar.vol_base for bar in self._store.bars_1m(*key)}
        fresh = await source.fetch_klines_1m(_MARKET, self._symbol, lo, hi)
        changed = [bar.open_ms for bar in fresh if before.get(bar.open_ms) != bar.vol_base]
        if changed:
            self._store.upsert_bars_1m(fresh)
        _log.info("trade_fill_bars_rechecked", venue=self._venue, start_ms=lo, end_ms=hi,
                  changed=changed)  # fmt: skip
        return bool(changed)

    def _settle(self, plan: _Plan, tape: Tape, check: FillCheck) -> StepResult:
        """按比对结论写入或拒收，并记下这一批。"""
        window, now_ms = plan.window, self._clock.now_ms()
        trades = sum(flow.trades for open_ms, flow in tape.flows.items() if open_ms in window)
        status: FillStatus = "done" if check.ok else "rejected"
        batch = TradeFillBatch(
            self._venue, _MARKET, self._symbol, window.start_ms, window.end_ms, status,
            tape.first_id, tape.last_id, trades, 0, check.overlap_minutes,
            check.overlap_dev_pct, check.volume_dev_pct, now_ms,
            now_ms + round(self.policy.retry_h * HOUR_MS),
        )  # fmt: skip
        written = self._store.commit_trade_fill(batch, self._buckets(tape, check))
        log = _log.info if check.ok else _log.warning
        log(
            "trade_fill_done" if check.ok else "trade_fill_rejected",
            venue=self._venue, start_ms=window.start_ms, end_ms=window.end_ms, written=written,
            trades=trades, requests=tape.requests, overlap_minutes=check.overlap_minutes,
            overlap_dev_pct=check.overlap_dev_pct, volume_dev_pct=check.volume_dev_pct,
            gap_minutes_left=plan.gaps - written,
        )  # fmt: skip
        if not check.ok:
            self._rejection = (
                f"成交回补与已有数据对不上，已拒收一批，{self.policy.retry_h:g} 小时后重试"
            )
            return StepResult.REJECTED
        self._rejection, self._last_ok_ms = None, now_ms
        return StepResult.FILLED

    def _buckets(self, tape: Tape, check: FillCheck) -> Sequence[TradeBucket]:
        if not check.ok:
            return ()
        flows = ((open_ms, tape.flows.get(open_ms, MinuteFlow())) for open_ms in check.targets)
        return tuple(
            TradeBucket(
                self._venue, _MARKET, self._symbol, open_ms,
                flow.buy_base, flow.sell_base, flow.trades, True,
            )
            for open_ms, flow in flows
        )  # fmt: skip

    def _failed(self, exc: Exception) -> StepResult:
        """记下失败并算出要歇多久：逐次翻倍，且不短于交易所要求的时长。"""
        self._failures += 1
        policy = self.policy
        backoff_s = min(policy.cooldown_s * 2 ** min(self._failures - 1, 16), policy.cooldown_max_s)
        told_s = exc.retry_after_s if isinstance(exc, RateLimitedError) else None
        self._cooldown_s = max(backoff_s, told_s or 0.0)
        log = _log.warning if isinstance(exc, CollectorError) else _log.exception
        log(
            "trade_fill_failed", venue=self._venue, error=type(exc).__name__,
            detail=str(exc)[:_ERROR_CHARS], failures=self._failures, wait_s=self._cooldown_s,
        )  # fmt: skip
        if self._failures >= policy.alarm_failures:
            self._outage = f"成交回补连续失败 {self._failures} 次：{type(exc).__name__}"
        return StepResult.FAILED


def build_trade_filler(
    settings: Settings,
    sources: Sources,
    store: FillStore,
    clock: Clock,
    retention_ms: int | None,
    *,
    ready: Callable[[], bool] = lambda: True,
) -> TradeFiller | None:
    """按配置装配；天数为 0、或没有能翻页取成交的采集器时返回 None。

    配置的天数比行情库的保留期还长时取较短的：多补的会被清掉、又被当成缺口，来回白补。
    """
    source = next((item for item in sources.rest if isinstance(item, TradeHistorySource)), None)
    days = settings.coinbase_backfill_days
    if days == 0 or source is None:
        _log.info("trade_fill_disabled", days=days, source=source is not None)
        return None
    if retention_ms is not None and days * DAY_MS > retention_ms:
        kept = max(retention_ms // DAY_MS, 1)
        _log.warning("trade_fill_days_limited", configured_days=days, retention_days=kept)
        days = kept
    policy = FillPolicy(days=days, retention_ms=retention_ms)
    return TradeFiller(source, store, settings.symbol, clock, policy, ready=ready)
