"""只读市场库的假实现。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from chain.domain import SRC_MARKET_DB, LiqMinute, MktBar1m, SourceHealth
from chain.errors import MarketDbError
from chain.marketdb.context import ContextNote
from chain.testing.clock import ManualClock

__all__ = ["FakeMarketReader"]


@dataclass(slots=True)
class FakeMarketReader:
    """`MarketReader`：数据放在内存里。

    Attributes:
        available: False 模拟「没配置 / 版本不符」：读方法返回空、`health().ok` 为 False。
        broken: True 模拟查询失败：读方法抛 `MarketDbError`。
        context: 行情侧最近一轮的上下文；没有为 None。
    """

    clock: ManualClock
    bars: Sequence[MktBar1m] = ()
    liqs: Sequence[LiqMinute] = ()
    available: bool = True
    broken: bool = False
    closed: int = 0
    context: ContextNote | None = None

    def _guard(self) -> bool:
        if self.broken:
            raise MarketDbError("行情库查询失败（测试注入）")
        return self.available

    def bars_1m(
        self, venue: str, market: str, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[MktBar1m, ...]:
        """窗口内该序列的条，升序。"""
        if not self._guard():
            return ()
        key = (venue, market, symbol)
        rows = (b for b in self.bars if (b.venue, b.market, b.symbol) == key)
        kept = (b for b in rows if start_ms <= b.open_ms < end_ms)
        return tuple(sorted(kept, key=lambda b: b.open_ms))

    def liq_minutes(self, symbol: str, start_ms: int, end_ms: int) -> tuple[LiqMinute, ...]:
        """窗口内全部场所的强平桶，按 `(open_ms, venue)` 升序。"""
        if not self._guard():
            return ()
        rows = (m for m in self.liqs if m.symbol == symbol and start_ms <= m.open_ms < end_ms)
        return tuple(sorted(rows, key=lambda m: (m.open_ms, m.venue)))

    def latest_bar_ms(self, venue: str, market: str, symbol: str) -> int | None:
        """该序列最新一根的开盘时刻。"""
        rows = self.bars_1m(venue, market, symbol, 0, 2**62)
        return rows[-1].open_ms if rows else None

    def sentinel_context(self) -> ContextNote | None:
        """`ContextReader`：库不可用或查询失败时没有，不抛异常。"""
        return self.context if self.available and not self.broken else None

    def health(self) -> SourceHealth:
        """`available` 且没坏即正常。"""
        ok = self.available and not self.broken
        return SourceHealth(
            source=SRC_MARKET_DB,
            ok=ok,
            last_ok_ms=self.clock.now_ms() if ok else None,
            latency_ms=1 if ok else None,
            error=None if ok else "行情库不可用",
        )

    def close(self) -> None:
        """可重复调用。"""
        self.closed += 1
