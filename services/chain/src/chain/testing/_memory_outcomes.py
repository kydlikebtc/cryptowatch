"""内存版 `OutcomeStore`。"""

from __future__ import annotations

from collections.abc import Sequence

from chain.ports_outcomes import OutcomeGiveup
from chain.testing._memory_table import MemoryTable
from quant.labels import Label
from quant.outcomes import Outcome, OutcomeEvent

__all__ = ["MemoryOutcomeStore"]


class MemoryOutcomeStore:
    """语义与 `chain.ports_outcomes.OutcomeStore` 一致。"""

    def __init__(self) -> None:
        self._registered = MemoryTable[OutcomeEvent](
            lambda e: e.event_id, lambda e: (e.ts_ms, e.event_id)
        )
        self._outcomes = MemoryTable[Outcome](lambda o: (o.event_id, o.window_h))
        self._giveups = MemoryTable[OutcomeGiveup](lambda g: (g.event_id, g.window_h))
        self._labels: dict[str, MemoryTable[Label]] = {}

    def register_outcome_events(self, events: Sequence[OutcomeEvent]) -> int:
        return self._registered.insert_new(events)

    def outcome_events(self, rule_version: str) -> tuple[OutcomeEvent, ...]:
        return self._registered.select(lambda e: e.rule_version == rule_version)

    def pending_outcome_events(self, window_h: int, until_ms: int) -> tuple[OutcomeEvent, ...]:
        done = (self._outcomes, self._giveups)
        return self._registered.select(
            lambda e: (
                e.ts_ms <= until_ms
                and all(table.get((e.event_id, window_h)) is None for table in done)
            )
        )

    def insert_outcomes(self, outcomes: Sequence[Outcome]) -> int:
        return self._outcomes.insert_new(outcomes)

    def outcomes(self, rule_version: str) -> tuple[Outcome, ...]:
        ids = {e.event_id for e in self.outcome_events(rule_version)}
        return self._outcomes.select(lambda o: o.event_id in ids)

    def insert_outcome_giveups(self, giveups: Sequence[OutcomeGiveup]) -> int:
        return self._giveups.insert_new(giveups)

    def outcome_giveups(self) -> tuple[OutcomeGiveup, ...]:
        return self._giveups.select()

    def insert_baseline_labels(self, rule_version: str, labels: Sequence[Label]) -> int:
        table = self._labels.setdefault(
            rule_version, MemoryTable[Label](lambda x: (x.window_h, x.t_ms))
        )
        return table.insert_new(labels)

    def baseline_labels(self, rule_version: str, window_h: int, start_ms: int) -> tuple[Label, ...]:
        table = self._labels.get(rule_version)
        if table is None:
            return ()
        return table.select(lambda x: x.window_h == window_h and x.t_ms >= start_ms)
