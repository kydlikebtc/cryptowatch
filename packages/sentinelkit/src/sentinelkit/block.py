"""事件流区块：展示顺序、条数上限、按类别的窗口计数与窗口内的重要事件（纯函数）。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Final

from common.logging import get_logger
from contract import (
    MAX_IMPORTANT_EVENTS,
    SENTINEL_CATS,
    CatCount,
    SentinelEvent,
    SentinelsBlock,
    is_important,
)
from sentinelkit.config import EngineCfg

__all__ = ["build_sentinels_block", "sort_events"]

_log = get_logger(__name__)

_HOUR_MS: Final = 3_600_000


def sort_events(events: Sequence[SentinelEvent]) -> tuple[SentinelEvent, ...]:
    """事件流的展示顺序：`ts_ms` 降序，同刻按 `id` 升序。"""
    return tuple(sorted(events, key=lambda event: (-event.ts_ms, event.id)))


def _cap_important(important: tuple[SentinelEvent, ...], now_ms: int) -> tuple[SentinelEvent, ...]:
    """超出 `MAX_IMPORTANT_EVENTS` 时先留 alert、再留最新的 warn，并记一条日志。"""
    if len(important) <= MAX_IMPORTANT_EVENTS:
        return important
    alerts = tuple(event for event in important if event.severity == "alert")
    warns = tuple(event for event in important if event.severity != "alert")
    kept_alerts = alerts[:MAX_IMPORTANT_EVENTS]
    kept_warns = warns[: MAX_IMPORTANT_EVENTS - len(kept_alerts)]
    _log.info(
        "sentinel_important_truncated",
        now_ms=now_ms,
        total=len(important),
        kept=len(kept_alerts) + len(kept_warns),
        dropped_alerts=len(alerts) - len(kept_alerts),
        dropped_warns=len(warns) - len(kept_warns),
    )
    return sort_events((*kept_alerts, *kept_warns))


def build_sentinels_block(
    events: Sequence[SentinelEvent], now_ms: int, cfg: EngineCfg
) -> SentinelsBlock:
    """组装事件流块：最近 `engine.block_events` 条事件 + 近 `counts_window_h` 小时的计数与重要事件。

    窗口为 `ts_ms ≥ now_ms − counts_window_h 小时`（含本轮刚发出的事件）；计数与重要事件都不受
    `block_events` 影响，低严重度事件刷屏时当天的重要事件仍然看得到。

    Args:
        events: 近期事件（含本轮新事件；必须覆盖整个窗口），顺序不限、可含重复 id（按 id 去重）。
        now_ms: 本轮时刻（窗口的右端）。
        cfg: 提供类别中文名、条数上限与 `rule_version`。
    """
    ordered = sort_events(tuple({event.id: event for event in events}.values()))
    since_ms = now_ms - round(cfg.engine.counts_window_h * _HOUR_MS)
    window = tuple(event for event in ordered if event.ts_ms >= since_ms)
    per_cat = Counter(event.cat for event in window)
    important = tuple(event for event in window if is_important(event))
    return SentinelsBlock(
        events=ordered[: cfg.engine.block_events],
        counts_24h=tuple(
            CatCount(cat=cat, name=cfg.categories.get(cat, cat), n=per_cat[cat])
            for cat in SENTINEL_CATS
        ),
        rule_version=cfg.rule_version,
        important=_cap_important(important, now_ms),
        important_n_24h=len(important),
    )
