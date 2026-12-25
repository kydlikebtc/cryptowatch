"""成交流 → 1 分钟主动买卖量桶（`TradeBucket`）的聚合器，与场所和传输无关。

规则（对应 `market.ports.TradeStream.buckets` 的约定）：

- 按**成交时间**归桶；一分钟走完再过 `grace_ms` 的宽限才产出，乱序但没越过宽限的成交照常计入。
- 同一分钟内按成交 id 去重（重连后交易所可能重放）。
- 桶只有在「整分钟连接在线 + 序号无缺口 + 没有解码失败」时才 `complete=True`；
  断线、缺口期间的分钟照常产出但 `complete=False`，量是「已知的下界」，不许当成完整的 0。
  「整分钟在线」要在线到这一分钟结束后再过 `grace_ms`：成交推过来有延迟，断在分钟边界上时
  最后几笔可能还在路上。
- 已产出的分钟在 `revise_minutes` 内如果又来了迟到成交、或事后才发现缺口，会**重发**一个修订桶
  （`Store.upsert_trade_buckets` 幂等，后写覆盖先写）。修订先攒 `revise_window_ms` 再发一次，
  见 `revisions`；再早的迟到成交只能丢弃并计数。
- **迟到不等于不完整**。同一条连接按序送达，网络停顿后积压的成交补上，这一分钟就是全的；
  各场所能拿出的连续性依据不同：Coinbase 与 OKX 看成交编号有没有缺口，Bybit 没有可用的连续序号，
  只能看连接有没有断过。拿不出依据的仍算不完整——重连之后才冒出来的旧成交就是如此：
  它恰好说明断线之前漏过。

聚合器内部的累加器是可变的（逐笔累加、id 集合），但不外泄；产出的 `TradeBucket` 不可变。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Final

from common.logging import get_logger
from market.collectors.cex.revisions import NO_REVISIONS, Revision, Revisions, note, take_due
from market.domain import MarketKind, TradeBucket, Venue

__all__ = ["MINUTE_MS", "AggConfig", "AggStats", "Trade", "TradeAggregator", "minute_floor"]

MINUTE_MS: Final = 60_000
_log = get_logger(__name__)


def minute_floor(ts_ms: int) -> int:
    """所在整分钟的起点。"""
    return ts_ms - ts_ms % MINUTE_MS


@dataclass(frozen=True, slots=True)
class Trade:
    """归一化后的一条成交（或交易所按 taker 订单聚合后的一条）。

    Attributes:
        trade_id: 场所内唯一的成交 id（聚合成交取最后一笔的 id），用于去重。
        ts_ms: 成交时间，UTC 毫秒。
        base: 成交量，标的币数量（合约张数已换算）。
        taker_buy: taker 是否为买方。
        count: 这条消息聚合的成交笔数。
        seq_first / seq_last: 这条消息覆盖的连续序号区间（闭区间）；
            场所没有可用的连续序号时为 None。
    """

    trade_id: str
    ts_ms: int
    base: float
    taker_buy: bool
    count: int = 1
    seq_first: int | None = None
    seq_last: int | None = None


@dataclass(frozen=True, slots=True)
class AggConfig:
    """聚合参数（自定基线，可按场所覆盖）。

    Attributes:
        grace_ms: 一分钟结束后再等多久才产出，容纳乱序与网络延迟。
        revise_minutes: 已产出的分钟保留多少个，用于迟到成交 / 事后缺口的修订重发。
        max_pending_seqs: 逐个跟踪的缺失序号上限；超过就直接把这段时间判为缺口，不再等补齐。
        revise_window_ms: 修订攒多久再重发一次；0 表示不攒。
    """

    grace_ms: int = 2_000
    revise_minutes: int = 2
    max_pending_seqs: int = 2_000
    revise_window_ms: int = 3_000

    def __post_init__(self) -> None:
        if min(self.grace_ms, self.revise_minutes, self.max_pending_seqs) < 0 or (
            self.revise_window_ms < 0
        ):
            raise ValueError(f"聚合参数不能为负: {self}")


@dataclass(frozen=True, slots=True)
class AggStats:
    """累计计数，供日志与测试观察。"""

    trades: int = 0
    duplicates: int = 0
    late_dropped: int = 0
    seq_gaps: int = 0
    revised: int = 0


@dataclass(slots=True)
class _Acc:
    """一分钟的累加器（内部可变，不外泄）。"""

    buy_base: float = 0.0
    sell_base: float = 0.0
    trades: int = 0
    ids: set[str] = field(default_factory=set)


class TradeAggregator:
    """单个 (场所, 市场, 标的) 的成交聚合状态机；不做 IO，时间全部由调用方传入。"""

    def __init__(
        self, *, venue: Venue, market: MarketKind, symbol: str, start_ms: int, config: AggConfig
    ) -> None:
        self._venue: Venue = venue
        self._market: MarketKind = market
        self._symbol = symbol
        self._cfg = config
        self._first_open = minute_floor(start_ms)
        self._next_open = self._first_open
        self._accs: dict[int, _Acc] = {}
        self._flagged: set[int] = set()
        self._revisions: Revisions = NO_REVISIONS
        self._emitted: dict[int, bool] = {}  # 已产出的分钟最近一次发出去的 complete
        self._offline_from: int | None = start_ms
        self._online_from = start_ms
        self._expected_seq: int | None = None
        self._last_seq_ts = start_ms
        self._pending: dict[int, tuple[int, int]] = {}
        self._stats = AggStats()
        self._log = _log.bind(venue=venue, market=market, symbol=symbol)

    @property
    def stats(self) -> AggStats:
        return self._stats

    @property
    def offline(self) -> bool:
        """当前处在断线区间里（还没确认重新覆盖）。"""
        return self._offline_from is not None

    # ------------------------------------------------------------ 连接状态
    def set_offline(self, from_ms: int) -> None:
        """`from_ms` 是最后一次确定收到报文的时刻；重复调用保留最早的起点。

        不可信的起点再往前推 `grace_ms`：那之前刚成交的可能还没推到就断了。
        """
        if self._offline_from is not None:
            return
        self._offline_from = from_ms - self._cfg.grace_ms
        self._mark(self._offline_from, self._next_open - 1)

    def set_online(self, now_ms: int) -> None:
        """订阅确认：把断线区间标成缺口，并重置序号基准（区间内的丢失已按时间标记）。"""
        if self._offline_from is not None:
            self._mark(self._offline_from, now_ms)
            self._online_from = now_ms
        self._offline_from = None
        self._expected_seq = None

    def mark_gap(self, from_ms: int, to_ms: int) -> None:
        """`[from_ms, to_ms]` 内可能丢了成交（解码失败、缺口过大等）：涉及的分钟一律不完整。"""
        self._mark(from_ms, to_ms)

    def anchor(self, seq: int, ts_ms: int) -> None:
        """序号锚点（如 Coinbase 订阅后的 `last_match`）：只校准期望序号，不计量。"""
        expected = self._expected_seq
        if expected is not None and seq >= expected:
            self._open_seq_gap(expected, seq, self._last_seq_ts, ts_ms)
        self._expected_seq = seq + 1 if expected is None else max(expected, seq + 1)
        self._last_seq_ts = max(self._last_seq_ts, ts_ms)

    # ------------------------------------------------------------ 成交
    def add(self, trade: Trade) -> None:
        """计入一条成交：先做序号连续性检查，再去重并归入它所在的分钟。"""
        self._track_seq(trade)
        open_ms = minute_floor(trade.ts_ms)
        if open_ms < self._first_open:
            return
        if open_ms < self._retained_from():
            self._stats = replace(self._stats, late_dropped=self._stats.late_dropped + 1)
            self._log.debug("trade_late_dropped", trade_id=trade.trade_id, ts_ms=trade.ts_ms)
            return
        acc = self._accs.setdefault(open_ms, _Acc())
        if trade.trade_id in acc.ids:
            self._stats = replace(self._stats, duplicates=self._stats.duplicates + 1)
            return
        acc.ids.add(trade.trade_id)
        acc.trades += trade.count
        if trade.taker_buy:
            acc.buy_base += trade.base
        else:
            acc.sell_base += trade.base
        self._stats = replace(self._stats, trades=self._stats.trades + trade.count)
        if open_ms < self._next_open:
            if open_ms < self._online_from:  # 当前连接没有从头覆盖这一分钟，证明不了补齐
                self._flagged.add(open_ms)
            self._revisions = note(self._revisions, open_ms, merged=trade.count)

    def _track_seq(self, trade: Trade) -> None:
        if trade.seq_first is None or trade.seq_last is None:
            return
        expected = self._expected_seq
        if expected is not None and trade.seq_first > expected:
            self._open_seq_gap(expected, trade.seq_first - 1, self._last_seq_ts, trade.ts_ms)
        elif expected is not None and trade.seq_first < expected:
            for seq in range(trade.seq_first, trade.seq_last + 1):
                span = self._pending.pop(seq, None)
                if span is not None:
                    self._review(*span)
        self._expected_seq = max(expected or 0, trade.seq_last + 1)
        self._last_seq_ts = max(self._last_seq_ts, trade.ts_ms)

    def _open_seq_gap(self, first: int, last: int, from_ms: int, to_ms: int) -> None:
        """序号 `[first, last]` 缺失，丢失的成交落在 `[from_ms, to_ms]` 之间。"""
        missing = last - first + 1
        self._stats = replace(self._stats, seq_gaps=self._stats.seq_gaps + 1)
        self._log.warning(
            "trade_seq_gap", first=first, last=last, missing=missing, from_ms=from_ms, to_ms=to_ms
        )
        if len(self._pending) + missing > self._cfg.max_pending_seqs:
            self._mark(from_ms, to_ms)
            return
        for seq in range(first, last + 1):
            self._pending[seq] = (from_ms, to_ms)
        self._review(from_ms, to_ms)

    # ------------------------------------------------------------ 产出
    def drain(self, now_ms: int) -> tuple[TradeBucket, ...]:
        """产出所有已走完（含宽限）的分钟，外加攒够窗口的修订；修订在前，各按 open_ms 升序。"""
        closing: list[int] = []
        while self._next_open + MINUTE_MS + self._cfg.grace_ms <= now_ms:
            closing.append(self._next_open)
            self._next_open += MINUTE_MS
        self._revisions, due = take_due(
            self._revisions,
            now_ms,
            window_ms=self._cfg.revise_window_ms,
            keep_from=self._retained_from(),
        )
        revised = self._reissue(due)
        emitted = [self._close_minute(open_ms) for open_ms in closing]
        self._prune()
        return (*revised, *emitted)

    def flush(self) -> tuple[TradeBucket, ...]:
        """流要停了：把还在等窗口的修订立即放出来。没走完的分钟不产出。"""
        due, self._revisions = self._revisions, NO_REVISIONS
        return tuple(self._reissue(due))

    def _reissue(self, due: Revisions) -> list[TradeBucket]:
        """重发攒好的修订，每个分钟记一条日志；什么都没变的（缺口在窗口内补齐了）不重发。"""
        revised = []
        for open_ms, revision in due.items():
            bucket = self._bucket(open_ms)
            changed = bucket.complete is not self._emitted.get(open_ms)
            if revision.merged == 0 and not changed:
                continue
            self._emitted[open_ms] = bucket.complete
            self._stats = replace(self._stats, revised=self._stats.revised + 1)
            self._log_revision(bucket, revision, changed=changed)
            revised.append(bucket)
        return revised

    def _log_revision(self, bucket: TradeBucket, revision: Revision, *, changed: bool) -> None:
        emit = self._log.warning if changed and not bucket.complete else self._log.info
        emit(
            "trade_buckets_revised",
            open_ms=bucket.open_ms,
            merged=revision.merged,
            complete=bucket.complete,
            complete_changed=changed,
            buy_base=round(bucket.buy_base, 8),
            sell_base=round(bucket.sell_base, 8),
            trades=bucket.trades,
        )

    def _close_minute(self, open_ms: int) -> TradeBucket:
        if self._offline_from is not None and self._offline_from < open_ms + MINUTE_MS:
            self._flagged.add(open_ms)
        self._accs.setdefault(open_ms, _Acc())
        bucket = self._bucket(open_ms)
        self._emitted[open_ms] = bucket.complete
        return bucket

    def _unfilled(self, open_ms: int) -> bool:
        """这一分钟里还有没补齐的序号。"""
        return any(
            minute_floor(lo) <= open_ms <= minute_floor(hi) for lo, hi in self._pending.values()
        )

    def _bucket(self, open_ms: int) -> TradeBucket:
        acc = self._accs.get(open_ms, _Acc())
        return TradeBucket(
            venue=self._venue,
            market=self._market,
            symbol=self._symbol,
            open_ms=open_ms,
            buy_base=acc.buy_base,
            sell_base=acc.sell_base,
            trades=acc.trades,
            complete=open_ms not in self._flagged and not self._unfilled(open_ms),
        )

    # ------------------------------------------------------------ 内部
    def _retained_from(self) -> int:
        """仍可修订的最早分钟：更早的累加器已丢弃。"""
        return max(self._first_open, self._next_open - self._cfg.revise_minutes * MINUTE_MS)

    def _mark(self, from_ms: int, to_ms: int) -> None:
        """把 `[from_ms, to_ms]` 涉及的分钟标为不完整；已按完整产出过的排队重发。"""
        open_ms = max(minute_floor(from_ms), self._retained_from())
        last = minute_floor(to_ms)
        while open_ms <= last:
            if open_ms not in self._flagged:
                self._flagged.add(open_ms)
                if open_ms < self._next_open:
                    self._revisions = note(self._revisions, open_ms, merged=0)
            open_ms += MINUTE_MS

    def _review(self, from_ms: int, to_ms: int) -> None:
        """`[from_ms, to_ms]` 的序号缺口有变化（新露出或补上）：已产出的分钟排队重新判定。"""
        open_ms = max(minute_floor(from_ms), self._retained_from())
        while open_ms <= to_ms and open_ms < self._next_open:
            self._revisions = note(self._revisions, open_ms, merged=0)
            open_ms += MINUTE_MS

    def _prune(self) -> None:
        keep_from = self._retained_from()
        for open_ms in [m for m in self._accs if m < keep_from]:
            del self._accs[open_ms]
        self._emitted = {m: done for m, done in self._emitted.items() if m >= keep_from}
        self._flagged = {m for m in self._flagged if m >= keep_from}
        self._pending = {
            seq: span
            for seq, span in self._pending.items()
            if minute_floor(span[1]) >= keep_from  # 还能修订的分钟：补齐了就改回完整
        }
