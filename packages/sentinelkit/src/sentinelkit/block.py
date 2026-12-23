"""事件流区块：展示顺序、条数上限与按类别的窗口计数（纯函数）。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Final

from contract import SENTINEL_CATS, CatCount, SentinelEvent, SentinelsBlock
from sentinelkit.config import EngineCfg

__all__ = ["build_sentinels_block", "sort_events"]

_HOUR_MS: Final = 3_600_000


def sort_events(events: Sequence[SentinelEvent]) -> tuple[SentinelEvent, ...]:
    """事件流的展示顺序：`ts_ms` 降序，同刻按 `id` 升序。"""
    return tuple(sorted(events, key=lambda event: (-event.ts_ms, event.id)))


def build_sentinels_block(
    events: Sequence[SentinelEvent], now_ms: int, cfg: EngineCfg
) -> SentinelsBlock:
    """组装事件流块：最近 `engine.block_events` 条事件 + 每类近 `counts_window_h` 小时计数。

    计数窗口为 `ts_ms ≥ now_ms − counts_window_h 小时`（含本轮刚发出的事件），不受条数上限影响。

    Args:
        events: 近期事件（含本轮新事件；至少覆盖计数窗口），顺序不限、可含重复 id（按 id 去重）。
        now_ms: 本轮时刻（计数窗口的右端）。
        cfg: 提供类别中文名、条数上限与 `rule_version`。
    """
    unique = tuple({event.id: event for event in events}.values())
    since_ms = now_ms - round(cfg.engine.counts_window_h * _HOUR_MS)
    per_cat = Counter(event.cat for event in unique if event.ts_ms >= since_ms)
    counts = tuple(
        CatCount(cat=cat, name=cfg.categories.get(cat, cat), n=per_cat[cat])
        for cat in SENTINEL_CATS
    )
    shown = sort_events(unique)[: cfg.engine.block_events]
    return SentinelsBlock(events=shown, counts_24h=counts, rule_version=cfg.rule_version)
