"""存储端口里与哨兵事后表现有关的部分（P5 规格第 3 节），并入 `chain.ports_store.ChainStore`。

登记表自带事件要素，不依赖事件表的保留期：事件被清理之后，统计照样完整。这里的四张表长期保留。
约定同 `chain.ports_store`：同步、幂等、返回新写入的行数、失败抛 `chain.errors.StorageError`。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from quant.labels import Label
from quant.outcomes import Outcome, OutcomeEvent

__all__ = ["OutcomeGiveup", "OutcomeStore"]


@dataclass(frozen=True, slots=True)
class OutcomeGiveup:
    """一条（事件，窗口）的放弃记录：超过期限仍填不上，不再重试。

    Attributes:
        reason: 原因，见 `quant.outcomes.Fill.reason`，如 "low_coverage"。
        at_ms: 放弃的时刻。
    """

    event_id: str
    window_h: int
    reason: str
    at_ms: int


class OutcomeStore(Protocol):
    """登记的事件、回填结果、放弃记录、基准标签；都是**先写入的为准**，不覆盖。"""

    def register_outcome_events(self, events: Sequence[OutcomeEvent]) -> int:
        """登记事件（主键 event_id），返回新登记的条数。"""
        ...

    def outcome_events(self, rule_version: str) -> tuple[OutcomeEvent, ...]:
        """该哨兵规则版本登记在册的全部事件，按 `(ts_ms, event_id)` 升序。"""
        ...

    def pending_outcome_events(self, window_h: int, until_ms: int) -> tuple[OutcomeEvent, ...]:
        """这个窗口还没回填也没放弃、触发时刻 `≤ until_ms` 的事件（不分规则版本），顺序同上。"""
        ...

    def insert_outcomes(self, outcomes: Sequence[Outcome]) -> int:
        """写入回填结果（主键 event_id + window_h）。"""
        ...

    def outcomes(self, rule_version: str) -> tuple[Outcome, ...]:
        """该哨兵规则版本的全部回填结果，按 `(event_id, window_h)` 升序。"""
        ...

    def insert_outcome_giveups(self, giveups: Sequence[OutcomeGiveup]) -> int:
        """记录放弃（主键 event_id + window_h）。"""
        ...

    def outcome_giveups(self) -> tuple[OutcomeGiveup, ...]:
        """全部放弃记录，按 `(event_id, window_h)` 升序。"""
        ...

    def insert_baseline_labels(self, rule_version: str, labels: Sequence[Label]) -> int:
        """写入基准标签（主键 rule_version + window_h + t_ms）。

        Args:
            rule_version: **事后表现规则**的版本（如 "outcomes-v1"），不是哨兵规则的版本。
        """
        ...

    def baseline_labels(self, rule_version: str, window_h: int, start_ms: int) -> tuple[Label, ...]:
        """一个窗口 `t_ms ≥ start_ms` 的基准标签，按 `t_ms` 升序。"""
        ...
