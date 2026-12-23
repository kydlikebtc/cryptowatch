"""内存版 `CexStore`。"""

from __future__ import annotations

from collections.abc import Sequence

from chain.domain import (
    BigTradeCell,
    CexVenue,
    DataRes,
    LiqOrder,
    MmrTier,
    OiPoint,
    RatioKind,
    RatioPoint,
    TakerPoint,
)
from chain.testing._memory_table import MemoryTable

__all__ = ["MemoryCexStore"]


class MemoryCexStore:
    """语义与 `chain.ports_store.CexStore` 一致。"""

    def __init__(self) -> None:
        self._oi = MemoryTable[OiPoint](lambda r: (r.ts_ms, r.venue, r.symbol, r.res))
        self._ratios = MemoryTable[RatioPoint](
            lambda r: (r.ts_ms, r.venue, r.symbol, r.kind, r.period)
        )
        self._taker = MemoryTable[TakerPoint](lambda r: (r.ts_ms, r.venue, r.symbol, r.res))
        self._orders = MemoryTable[LiqOrder](
            lambda r: (r.ts_ms, r.venue, r.side, r.price, r.size_base, r.symbol)
        )
        self._tiers = MemoryTable[MmrTier](lambda r: (r.venue, r.tier, r.symbol))
        self._big = MemoryTable[BigTradeCell](
            lambda r: (r.open_ms, r.venue, r.price_bin, r.tier, r.symbol)
        )

    def upsert_oi(self, points: Sequence[OiPoint]) -> int:
        return self._oi.upsert(points)

    def oi_points(
        self, venue: CexVenue, symbol: str, res: DataRes, start_ms: int, end_ms: int
    ) -> tuple[OiPoint, ...]:
        key = (venue, symbol, res)
        return self._oi.select(
            lambda r: (r.venue, r.symbol, r.res) == key and start_ms <= r.ts_ms < end_ms
        )

    def upsert_ratios(self, points: Sequence[RatioPoint]) -> int:
        return self._ratios.upsert(points)

    def ratio_points(
        self,
        venue: CexVenue,
        symbol: str,
        kind: RatioKind,
        period: DataRes,
        start_ms: int,
        end_ms: int,
    ) -> tuple[RatioPoint, ...]:
        key = (venue, symbol, kind, period)
        return self._ratios.select(
            lambda r: (r.venue, r.symbol, r.kind, r.period) == key and start_ms <= r.ts_ms < end_ms
        )

    def upsert_taker(self, points: Sequence[TakerPoint]) -> int:
        return self._taker.upsert(points)

    def taker_points(
        self, venue: CexVenue, symbol: str, res: DataRes, start_ms: int, end_ms: int
    ) -> tuple[TakerPoint, ...]:
        key = (venue, symbol, res)
        return self._taker.select(
            lambda r: (r.venue, r.symbol, r.res) == key and start_ms <= r.ts_ms < end_ms
        )

    def insert_liq_orders(self, orders: Sequence[LiqOrder]) -> int:
        return self._orders.insert_new(orders)

    def liq_orders(self, symbol: str, start_ms: int, end_ms: int) -> tuple[LiqOrder, ...]:
        return self._orders.select(lambda r: r.symbol == symbol and start_ms <= r.ts_ms < end_ms)

    def replace_mmr_tiers(self, venue: CexVenue, symbol: str, tiers: Sequence[MmrTier]) -> int:
        if not tiers or any((t.venue, t.symbol) != (venue, symbol) for t in tiers):
            raise ValueError("档位表不能为空，也不能混入别的场所或标的")
        self._tiers.delete(lambda r: (r.venue, r.symbol) == (venue, symbol))
        return self._tiers.upsert(tiers)

    def mmr_tiers(self, symbol: str) -> tuple[MmrTier, ...]:
        return self._tiers.select(lambda r: r.symbol == symbol)

    def upsert_big_trades(self, cells: Sequence[BigTradeCell]) -> int:
        return self._big.upsert(cells)

    def big_trades(self, symbol: str, start_ms: int, end_ms: int) -> tuple[BigTradeCell, ...]:
        return self._big.select(lambda r: r.symbol == symbol and start_ms <= r.open_ms < end_ms)

    def first_big_trade_ms(self, symbol: str) -> int | None:
        rows = self._big.select(lambda r: r.symbol == symbol)
        return rows[0].open_ms if rows else None

    def prune_cex(self, cutoff_ms: int) -> int:
        return (
            self._oi.delete(lambda r: r.ts_ms < cutoff_ms)
            + self._ratios.delete(lambda r: r.ts_ms < cutoff_ms)
            + self._taker.delete(lambda r: r.ts_ms < cutoff_ms)
            + self._orders.delete(lambda r: r.ts_ms < cutoff_ms)
            + self._big.delete(lambda r: r.open_ms < cutoff_ms)
        )
