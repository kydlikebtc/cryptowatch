"""内存版 `ChainStore`：不落盘，供计算、画像、宇宙、运行时的测试使用。

语义与真实现一致（幂等、左闭右开、升序）；真实现的正确性由 `chain/storage/` 自己的测试保证。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from chain.domain import BudgetMinute, CalcStateRecord, Delivery, MetricPoint
from chain.rules import RETENTION_TABLES
from chain.testing._memory_cex import MemoryCexStore
from chain.testing._memory_hl import MemoryHlStore
from chain.testing._memory_outcomes import MemoryOutcomeStore
from chain.testing._memory_table import MemoryTable
from contract import SentinelEvent

__all__ = ["MemoryChainStore"]


class MemoryChainStore(MemoryHlStore, MemoryCexStore, MemoryOutcomeStore):
    """完整的 `ChainStore`；`closed` 记录 `close()` 被调了几次。"""

    def __init__(self) -> None:
        MemoryHlStore.__init__(self)
        MemoryCexStore.__init__(self)
        MemoryOutcomeStore.__init__(self)
        self.closed = 0
        self._metrics = MemoryTable[MetricPoint](lambda r: (r.ts_ms, r.metric, r.symbol))
        self._states = MemoryTable[CalcStateRecord](lambda r: r.key)
        self._events = MemoryTable[SentinelEvent](
            lambda e: (e.dedup_key, e.ts_ms), lambda e: (e.ts_ms, e.id)
        )
        self._deliveries = MemoryTable[Delivery](lambda d: (d.event_id, d.channel))
        self._minutes = MemoryTable[BudgetMinute](lambda r: r.ts_ms)
        self._meta: dict[str, str] = {}

    def insert_metric_points(self, points: Sequence[MetricPoint]) -> int:
        return self._metrics.insert_new(points)

    def metric_points(
        self, metric: str, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[MetricPoint, ...]:
        key = (metric, symbol)
        return self._metrics.select(
            lambda r: (r.metric, r.symbol) == key and start_ms <= r.ts_ms < end_ms
        )

    def save_calc_state(self, record: CalcStateRecord) -> None:
        self._states.upsert([record])

    def load_calc_state(self, key: str) -> CalcStateRecord | None:
        return self._states.get(key)

    def delete_calc_states(self, prefix: str = "") -> int:
        return self._states.delete(lambda r: r.key.startswith(prefix))

    def insert_sentinel_events(self, events: Sequence[SentinelEvent]) -> int:
        return self._events.insert_new(events)

    def sentinel_events(self, start_ms: int, end_ms: int) -> tuple[SentinelEvent, ...]:
        return self._events.select(lambda e: start_ms <= e.ts_ms < end_ms)

    def latest_sentinel_events(self, limit: int) -> tuple[SentinelEvent, ...]:
        newest_first = sorted(self._events.select(), key=lambda e: (-e.ts_ms, e.id))
        return tuple(newest_first[:limit])

    def sentinel_events_by_key(self, dedup_key: str, since_ms: int) -> tuple[SentinelEvent, ...]:
        return self._events.select(lambda e: e.dedup_key == dedup_key and e.ts_ms >= since_ms)

    def prune_sentinel_events(self, cutoff_ms: int) -> int:
        doomed = {e.id for e in self._events.select(lambda e: e.ts_ms < cutoff_ms)}
        self._deliveries.delete(lambda d: d.event_id in doomed)
        return self._events.delete(lambda e: e.ts_ms < cutoff_ms)

    def record_delivery(self, delivery: Delivery) -> None:
        self._deliveries.upsert([delivery])

    def deliveries_for(self, event_ids: Sequence[str]) -> tuple[Delivery, ...]:
        wanted = set(event_ids)
        return self._deliveries.select(lambda d: d.event_id in wanted)

    def upsert_budget_minutes(self, rows: Sequence[BudgetMinute]) -> int:
        return self._minutes.upsert(rows)

    def budget_minutes(self, start_ms: int, end_ms: int) -> tuple[BudgetMinute, ...]:
        return self._minutes.select(lambda r: start_ms <= r.ts_ms < end_ms)

    def get_meta(self, key: str) -> str | None:
        return self._meta.get(key)

    def set_meta(self, key: str, value: str) -> None:
        self._meta[key] = value

    def prune(self, cutoffs: Mapping[str, int]) -> Mapping[str, int]:
        unknown = sorted(set(cutoffs) - set(RETENTION_TABLES))
        if unknown:
            raise ValueError(f"不支持清理的表: {unknown}")
        drop: dict[str, Callable[[int], int]] = {
            "hl_position_changes": lambda ms: self._changes.delete(lambda r: r.ts_ms < ms),
            "hl_agg_samples": lambda ms: self._agg.delete(lambda r: r.ts_ms < ms),
            "hl_tracked_trades": lambda ms: self._trades.delete(lambda r: r.ts_ms < ms),
            "hl_fills": lambda ms: self._fills.delete(lambda r: r.ts_ms < ms),
            "hl_cohorts": lambda ms: self._cohorts.delete(
                lambda r: r.closed_ms is not None and r.closed_ms < ms
            ),
            "hl_liq_events": lambda ms: self._liqs.delete(lambda r: r.ts_ms < ms),
            "hl_budget_minutes": lambda ms: self._minutes.delete(lambda r: r.ts_ms < ms),
        }
        return {table: drop[table](cutoff) for table, cutoff in cutoffs.items()}

    def close(self) -> None:
        self.closed += 1
