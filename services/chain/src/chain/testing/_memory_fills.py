"""内存版成交明细与它的汇总。"""

from __future__ import annotations

from collections.abc import Sequence

from chain.domain import FOLD_HOUR_MS, FillHistory, HlFill, HlFillHour
from chain.testing._memory_table import MemoryTable

__all__ = ["MemoryFillsStore"]


class MemoryFillsStore:
    """语义与 `chain.ports_store.HlStore` 的明细部分、`chain.ports_fills` 一致。"""

    def __init__(self) -> None:
        self._fills = MemoryTable[HlFill](
            lambda r: (r.address, r.ts_ms, r.tid), lambda r: (r.ts_ms, r.tid, r.address)
        )
        self._hours: dict[str, tuple[HlFillHour, ...]] = {}
        self._folded_to: dict[str, int] = {}
        self._fill_addresses: set[str] = set()

    def upsert_fills(self, rows: Sequence[HlFill]) -> int:
        self._fill_addresses |= {row.address for row in rows}
        kept = [row for row in rows if row.ts_ms >= self._folded_to.get(row.address, 0)]
        return self._fills.upsert(kept)

    def fills(self, address: str, start_ms: int, end_ms: int) -> tuple[HlFill, ...]:
        return self._fills.select(lambda r: r.address == address and start_ms <= r.ts_ms < end_ms)

    def fill_history(self, address: str, start_ms: int, end_ms: int) -> FillHistory:
        hours = tuple(
            row
            for row in self._hours.get(address, ())
            if start_ms - FOLD_HOUR_MS // 2 <= row.hour_ms < end_ms
        )
        fills = self.fills(address, start_ms, end_ms)
        return FillHistory(self._folded_to.get(address), hours, fills)

    def oldest_fill_ms(self, address: str) -> int | None:
        rows = self._fills.select(lambda r: r.address == address)
        return rows[0].ts_ms if rows else None

    def fold_fills(
        self,
        address: str,
        hours: Sequence[HlFillHour],
        *,
        from_ms: int | None,
        to_ms: int,
        fills_n: int,
    ) -> bool:
        if to_ms % FOLD_HOUR_MS or (from_ms is not None and to_ms <= from_ms):
            raise ValueError(f"折叠点必须是整点且向后推进: {from_ms} → {to_ms}")
        if address not in self._fill_addresses or self._folded_to.get(address) != from_ms:
            return False
        if len(self._fills.select(lambda r: r.address == address and r.ts_ms < to_ms)) != fills_n:
            return False
        self._hours[address] = (*self._hours.get(address, ()), *hours)
        self._fills.delete(lambda r: r.address == address and r.ts_ms < to_ms)
        self._folded_to[address] = to_ms
        return True

    def _prune_fills(self, cutoff_ms: int) -> int:
        self._hours = {
            address: tuple(row for row in rows if row.hour_ms + FOLD_HOUR_MS > cutoff_ms)
            for address, rows in self._hours.items()
        }
        return self._fills.delete(lambda r: r.ts_ms < cutoff_ms)
