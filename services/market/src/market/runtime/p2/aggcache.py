"""聚合条的增量缓存：线上每轮只重算 1m 序列新增的尾部，而不是把几个月的 1m 条整段再聚合一遍。

结果与 `aggregate_bars(全部 1m 条)` 逐条相同（测试断言）。只在计算线程里用，不加锁。
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass

from common.logging import get_logger
from market.calc._bars import aggregate_bars, bucket_start
from market.domain import Bar1m, MarketKind, Venue
from market.domain_p2 import BarAgg, Timeframe
from market.runtime.barcache import DEFAULT_REREAD_MIN

__all__ = ["AggCache"]

_log = get_logger(__name__)
_Key = tuple[Venue, MarketKind, Timeframe]


@dataclass(frozen=True, slots=True)
class _Entry:
    """一条序列某个周期上一次的聚合结果，以及当时那批 1m 条的「指纹」。"""

    first_ms: int
    count: int
    last_ms: int
    until_ms: int
    min_coverage: float
    out: tuple[BarAgg, ...]
    tail: tuple[Bar1m, ...] = ()

    def is_prefix_of(self, bars: Sequence[Bar1m], until_ms: int, min_coverage: float) -> bool:
        """这批 1m 条是不是在上一批后面追加出来的（开头没变、中间没被回补插入过）。"""
        return (
            self.min_coverage == min_coverage
            and until_ms >= self.until_ms
            and len(bars) >= self.count
            and bars[0].open_ms == self.first_ms
            and bars[self.count - 1].open_ms == self.last_ms
        )

    def revised_from(self, bars: Sequence[Bar1m]) -> int | None:
        """上一批的尾部在这一批里第一根变了值的 1m 条的开盘时刻；都没变为 None。

        只在 `is_prefix_of` 成立时调用（位置没变，只可能是值变了）。
        """
        start = self.count - len(self.tail)
        for offset, old in enumerate(self.tail):
            if bars[start + offset] != old:
                return old.open_ms
        return None


class AggCache:
    """按（场所，市场，周期）缓存聚合结果。

    回补往前面或中间填了历史条、窗口起点前移 / 后移、时钟回拨时，指纹对不上，整段重算。
    指纹比首尾与条数（中间插入必然让第 `count` 条换成别的条），外加上一批最后 `tail_bars` 根的值：
    1m 条的买卖量在收盘后的两三分钟里还可能被成交桶补上或修订（评审 L-07），`BarCache` 每轮重读
    那一段，这里发现值变了就从变动那根所在的桶起重算。更早的条写库后不再改值。
    """

    def __init__(self, *, tail_bars: int = DEFAULT_REREAD_MIN) -> None:
        if tail_bars < 0:
            raise ValueError(f"tail_bars 不能为负，收到 {tail_bars}")
        self._tail = tail_bars
        self._entries: dict[_Key, _Entry] = {}

    def aggregate(
        self, bars: Sequence[Bar1m], timeframe: Timeframe, *, until_ms: int, min_coverage: float
    ) -> tuple[BarAgg, ...]:
        """同 `aggregate_bars`，但能复用上一次的结果。`bars` 须是同一序列、升序。"""
        if not bars:
            return ()
        key: _Key = (bars[0].venue, bars[0].market, timeframe)
        entry = self._entries.get(key)
        if entry is not None and entry.is_prefix_of(bars, until_ms, min_coverage):
            revised_ms = entry.revised_from(bars)
            if revised_ms is not None:
                _log.info(
                    "agg_cache_tail_revised",
                    venue=key[0],
                    market=key[1],
                    timeframe=timeframe,
                    from_ms=revised_ms,
                )
            out = _extend(entry, bars, timeframe, until_ms, revised_ms)
        else:
            out = aggregate_bars(bars, timeframe, until_ms=until_ms, min_coverage=min_coverage)
            _log.debug(
                "agg_cache_rebuilt",
                venue=key[0],
                market=key[1],
                timeframe=timeframe,
                bars_1m=len(bars),
                bars=len(out),
                had_entry=entry is not None,
            )
        tail = tuple(bars[max(len(bars) - self._tail, 0) :]) if self._tail else ()
        self._entries[key] = _Entry(
            bars[0].open_ms, len(bars), bars[-1].open_ms, until_ms, min_coverage, out, tail
        )
        return out


def _extend(
    entry: _Entry,
    bars: Sequence[Bar1m],
    timeframe: Timeframe,
    until_ms: int,
    revised_ms: int | None,
) -> tuple[BarAgg, ...]:
    """保留边界之前的旧结果，只重算边界之后的桶。

    边界取「上次最后一根 1m 条所在的桶」与「上次收盘判定时刻所在的桶」里较早的那个：
    前者那个桶可能又多了几根 1m 条，后者那个桶上次还没收盘。尾部有 1m 条变了值（`revised_ms`）
    时再退到它所在的桶。更早的桶内容与收盘状态都不会再变。
    """
    boundary_ms = min(
        bucket_start(entry.last_ms, timeframe), bucket_start(entry.until_ms, timeframe)
    )
    if revised_ms is not None:
        boundary_ms = min(boundary_ms, bucket_start(revised_ms, timeframe))
    kept = entry.out[: bisect_left(entry.out, boundary_ms, key=lambda bar: bar.open_ms)]
    tail = bars[bisect_left(bars, boundary_ms, key=lambda bar: bar.open_ms) :]
    fresh = aggregate_bars(tail, timeframe, until_ms=until_ms, min_coverage=entry.min_coverage)
    return kept + fresh
