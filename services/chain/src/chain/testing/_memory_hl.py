"""内存版 `HlStore`。"""

from __future__ import annotations

from collections.abc import Sequence

from chain.domain import (
    HlAddress,
    HlAggSample,
    HlCohortRow,
    HlFill,
    HlLiqEventRow,
    HlPositionChange,
    HlPositionCur,
    HlProfile,
    HlTrackedTrade,
    PositionEdge,
)
from chain.testing._memory_table import MemoryTable

__all__ = ["MemoryHlStore"]


class MemoryHlStore:
    """语义与 `chain.ports_store.HlStore` 一致。"""

    def __init__(self) -> None:
        self._addresses = MemoryTable[HlAddress](lambda r: r.address)
        self._positions = MemoryTable[HlPositionCur](lambda r: (r.address, r.symbol))
        self._changes = MemoryTable[HlPositionChange](lambda r: (r.ts_ms, r.address, r.symbol))
        self._agg = MemoryTable[HlAggSample](lambda r: (r.ts_ms, r.symbol))
        self._trades = MemoryTable[HlTrackedTrade](
            lambda r: (r.tid, r.address), lambda r: (r.ts_ms, r.tid, r.address)
        )
        self._fills = MemoryTable[HlFill](
            lambda r: (r.address, r.tid), lambda r: (r.ts_ms, r.tid, r.address)
        )
        self._profiles = MemoryTable[HlProfile](lambda r: (r.address, r.window_days))
        self._cohorts = MemoryTable[HlCohortRow](lambda r: (r.band_lo, r.side, r.address))
        self._liqs = MemoryTable[HlLiqEventRow](lambda r: (r.ts_ms, r.address))

    def upsert_addresses(self, rows: Sequence[HlAddress]) -> int:
        return self._addresses.upsert(rows)

    def addresses(self) -> tuple[HlAddress, ...]:
        return self._addresses.select()

    def upsert_positions(self, rows: Sequence[HlPositionCur]) -> int:
        return self._positions.upsert(rows)

    def positions(self, symbol: str) -> tuple[HlPositionCur, ...]:
        return self._positions.select(lambda r: r.symbol == symbol)

    def insert_position_changes(self, rows: Sequence[HlPositionChange]) -> int:
        return self._changes.upsert(rows)

    def position_changes(
        self, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[HlPositionChange, ...]:
        return self._changes.select(lambda r: r.symbol == symbol and start_ms <= r.ts_ms < end_ms)

    def position_edges(self, symbol: str, start_ms: int, end_ms: int) -> tuple[PositionEdge, ...]:
        by_address: dict[str, list[HlPositionChange]] = {}
        for row in self.position_changes(symbol, start_ms, end_ms):
            by_address.setdefault(row.address, []).append(row)
        return tuple(
            PositionEdge(address, rows[0].ts_ms, rows[0].prev_size, rows[0].new_size,
                         rows[-1].new_size, len(rows))
            for address, rows in sorted(by_address.items())
        )  # fmt: skip

    def insert_agg_sample(self, sample: HlAggSample) -> None:
        self._agg.upsert([sample])

    def agg_samples(self, symbol: str, start_ms: int, end_ms: int) -> tuple[HlAggSample, ...]:
        return self._agg.select(lambda r: r.symbol == symbol and start_ms <= r.ts_ms < end_ms)

    def insert_tracked_trades(self, rows: Sequence[HlTrackedTrade]) -> int:
        return self._trades.upsert(rows)

    def tracked_trades(self, symbol: str, start_ms: int, end_ms: int) -> tuple[HlTrackedTrade, ...]:
        return self._trades.select(lambda r: r.symbol == symbol and start_ms <= r.ts_ms < end_ms)

    def upsert_fills(self, rows: Sequence[HlFill]) -> int:
        return self._fills.upsert(rows)

    def fills(self, address: str, start_ms: int, end_ms: int) -> tuple[HlFill, ...]:
        return self._fills.select(lambda r: r.address == address and start_ms <= r.ts_ms < end_ms)

    def upsert_profiles(self, rows: Sequence[HlProfile]) -> int:
        return self._profiles.upsert(rows)

    def profiles(self, window_days: int | None = None) -> tuple[HlProfile, ...]:
        return self._profiles.select(lambda r: window_days in (None, r.window_days))

    def upsert_cohorts(self, rows: Sequence[HlCohortRow]) -> int:
        return self._cohorts.upsert(rows)

    def cohorts(self) -> tuple[HlCohortRow, ...]:
        return self._cohorts.select()

    def upsert_hl_liq_events(self, rows: Sequence[HlLiqEventRow]) -> int:
        return self._liqs.upsert(rows)

    def hl_liq_events(self, symbol: str, start_ms: int, end_ms: int) -> tuple[HlLiqEventRow, ...]:
        return self._liqs.select(lambda r: r.symbol == symbol and start_ms <= r.ts_ms < end_ms)
