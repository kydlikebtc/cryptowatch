"""1m 条的进程内增量缓存：结构块每轮要读三所几个月的 1m 条，不能每分钟整段重读。"""

from __future__ import annotations

from bisect import bisect_left
from typing import Final

from common.logging import get_logger
from market.domain import Bar1m, MarketKind, Venue
from market.ports import Store
from market.runtime.tuning import MINUTE_MS

__all__ = ["DEFAULT_REREAD_MIN", "BarCache"]

DEFAULT_REREAD_MIN: Final = 5

_log = get_logger(__name__)
_Key = tuple[Venue, MarketKind, str]


class BarCache:
    """按序列缓存 `Store.bars_1m` 的结果，每次只读新增的尾部，外加重读最近 `reread_min` 根。

    回补会在后台往前面填历史条，所以每次都用 `count_bars_1m` 核对窗口内的条数：
    对不上就整段重读。

    最近几根要重读，是因为 1m 条的买卖量可能晚于 K 线本身才定下来（评审 L-07）：Bybit / OKX 的
    买卖量来自同分钟的成交桶，桶可能晚到，也可能在修订期内被改成「不完整」。只追加不重读的话，
    第一次读到的值会一直留在缓存里，线上与重启后的重建就对不上。修订只发生在成交流保留的最近
    两三分钟里，所以重读有界；窗口之外的修订本进程不再跟进（重启后的重建会读到）。

    只在计算线程里使用（同一时刻只有一轮计算），不加锁。
    """

    def __init__(self, store: Store, *, reread_min: int = DEFAULT_REREAD_MIN) -> None:
        if reread_min < 1:
            raise ValueError(f"reread_min 必须 ≥ 1，收到 {reread_min}")
        self._store = store
        self._reread = reread_min
        self._bars: dict[_Key, tuple[Bar1m, ...]] = {}

    @property
    def reread_min(self) -> int:
        """每次重读缓存里最近多少根 1m 条（聚合缓存据此决定盯住多长的尾部）。"""
        return self._reread

    def window(
        self, venue: Venue, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[Bar1m, ...]:
        """`open_ms ∈ [start_ms, end_ms)` 的 1m 条，升序（口径同 `Store.bars_1m`）。"""
        key = (venue, market, symbol)
        cached = self._bars.get(key, ())
        cached = cached[bisect_left(cached, start_ms, key=lambda bar: bar.open_ms) :]
        kept = cached[: max(len(cached) - self._reread, 0)]
        tail_from = kept[-1].open_ms + MINUTE_MS if kept else start_ms
        fresh = self._store.bars_1m(venue, market, symbol, tail_from, end_ms)
        merged = kept + fresh
        self._note_revised(key, cached[len(kept) :], fresh)
        expected = self._store.count_bars_1m(venue, market, symbol, start_ms, end_ms)
        if len(merged) != expected:
            _log.info(
                "bar_cache_reloaded",
                venue=venue,
                market=market,
                cached=len(merged),
                stored=expected,
            )
            merged = self._store.bars_1m(venue, market, symbol, start_ms, end_ms)
        self._bars[key] = merged
        return merged

    @staticmethod
    def _note_revised(key: _Key, before: tuple[Bar1m, ...], fresh: tuple[Bar1m, ...]) -> None:
        """重读的那几根里有值变了就记一笔（排查「线上与重建不一致」时要看）。"""
        now = {bar.open_ms: bar for bar in fresh}
        revised = [bar.open_ms for bar in before if now.get(bar.open_ms, bar) != bar]
        if revised:
            _log.info("bar_cache_tail_revised", venue=key[0], market=key[1], open_ms=revised)
