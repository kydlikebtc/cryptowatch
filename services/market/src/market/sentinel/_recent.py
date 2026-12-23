"""近期事件的只读索引：去重、冷却与每小时限量都从这里取数（纯函数，不碰时钟与库）。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from contract import SEVERITIES, SentinelEvent

__all__ = ["Recent", "index_recent"]

_HOUR_MS: Final = 3_600_000


@dataclass(frozen=True, slots=True)
class Recent:
    """近期事件的只读索引。

    Attributes:
        last_by_key: 去重键 → 该键最近一条事件的时刻。
        last_by_lane: （规则，方向）→ 它在**本轮之前**最近一条事件的时刻（冷却只约束上一轮及
            以前，且只约束同一方向：同一规则反方向的事件是另一件事）。
        hour_by_rank: 严重度序号（`SEVERITIES` 的下标）→ `ts_ms > now_ms − 1 小时` 的事件条数
            （按 id 去重）。
    """

    last_by_key: Mapping[str, int]
    last_by_lane: Mapping[tuple[str, int], int]
    hour_by_rank: Mapping[int, int]

    def hour_used(self, rank: int) -> int:
        """近一小时内严重度不低于 `rank` 的事件条数。"""
        return sum(count for level, count in self.hour_by_rank.items() if level >= rank)


def index_recent(recent_events: Sequence[SentinelEvent], now_ms: int) -> Recent:
    """把近期事件整理成索引；`now_ms` 是本轮时刻（冷却只看它之前的事件）。"""
    by_key: dict[str, int] = {}
    by_lane: dict[tuple[str, int], int] = {}
    hour: dict[str, int] = {}
    for event in recent_events:
        by_key[event.dedup_key] = max(by_key.get(event.dedup_key, event.ts_ms), event.ts_ms)
        if event.ts_ms < now_ms:
            lane = (event.rule_id, event.dir)
            by_lane[lane] = max(by_lane.get(lane, event.ts_ms), event.ts_ms)
        if event.ts_ms > now_ms - _HOUR_MS:
            hour[event.id] = SEVERITIES.index(event.severity)
    return Recent(by_key, by_lane, Counter(hour.values()))
