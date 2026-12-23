"""HL 权重占用的记账：逐分钟落库、近况统计、`budget-report` 的汇总（规格 5.1 / 第 12 节）。"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Sequence
from typing import Any, Final

from chain.domain import BUDGET_CATEGORIES, BudgetMinute
from chain.ports import OpsStore
from chain.runtime.parts import BudgetLedger
from chain.runtime.tuning import HOUR_MS, MINUTE_MS
from common.logging import get_logger

__all__ = ["BudgetLog", "build_budget_report"]

_log = get_logger(__name__)
_WINDOW_MS: Final = HOUR_MS
_PCT: Final = 100.0


class BudgetLog:
    """每轮把预算器里走完的分钟取走、落库，并留最近一小时在内存里。"""

    def __init__(self, ledger: BudgetLedger, store: OpsStore) -> None:
        self._ledger = ledger
        self._store = store
        self._recent: tuple[BudgetMinute, ...] = ()
        self._unsaved: tuple[BudgetMinute, ...] = ()

    async def restore(self, now_ms: int) -> None:
        """重启后接上最近一小时的记账。

        Raises:
            chain.errors.StorageError: 读库失败。
        """
        self._recent = await asyncio.to_thread(
            self._store.budget_minutes, now_ms - _WINDOW_MS, now_ms + 1
        )

    async def drain(self, now_ms: int) -> None:
        """取走新的分钟并落库；写不进留到下一轮，不抛异常。"""
        fresh = self._ledger.drain_minutes()
        self._recent = tuple(
            row for row in (*self._recent, *fresh) if row.ts_ms >= now_ms - _WINDOW_MS
        )
        self._unsaved = (*self._unsaved, *fresh)
        if not self._unsaved:
            return
        try:
            await asyncio.to_thread(self._store.upsert_budget_minutes, self._unsaved)
        except Exception as exc:
            _log.warning(
                "budget_minutes_not_saved", rows=len(self._unsaved), error=type(exc).__name__
            )
            self._unsaved = self._unsaved[-round(24 * HOUR_MS / MINUTE_MS) :]
            return
        self._unsaved = ()

    def used_1h(self) -> int:
        """近一小时花掉的权重（不含当前这一分钟）。"""
        return sum(row.used for row in self._recent)

    def rate_limited(self, now_ms: int, minutes: int = 10) -> int:
        """近 `minutes` 分钟收到的 429 次数；当前这一分钟要等它走完才计入。"""
        since = now_ms - (minutes + 1) * MINUTE_MS
        return sum(row.n_429 for row in self._recent if row.ts_ms > since)


def build_budget_report(
    rows: Sequence[BudgetMinute], start_ms: int, end_ms: int, *, limit_per_min: int
) -> dict[str, Any]:
    """`budget-report` 的输出（纯函数）。

    `avg_per_min` 按有记录的分钟平均；`minutes_missing` 是窗口里没有记录的分钟（服务没在跑）。
    """
    used = sum(row.used for row in rows)
    by_category: Counter[str] = Counter()
    for row in rows:
        by_category.update(dict(row.by_category))
    expected = (end_ms - start_ms) // MINUTE_MS
    avg = used / len(rows) if rows else 0.0
    return {
        "from_ms": start_ms,
        "to_ms": end_ms,
        "minutes": len(rows),
        "minutes_missing": max(0, expected - len(rows)),
        "used_total": used,
        "avg_per_min": round(avg, 1),
        "avg_share_of_limit_pct": round(avg / limit_per_min * _PCT, 1),
        "peak_60s": max((row.peak_60s for row in rows), default=0),
        "n_429": sum(row.n_429 for row in rows),
        "dropped": sum(row.dropped for row in rows),
        "by_category": {
            name: {
                "used": by_category[name],
                "share_pct": round(by_category[name] / used * _PCT, 1) if used else 0.0,
            }
            for name in BUDGET_CATEGORIES
        },
        "per_minute": [
            {
                "ts_ms": row.ts_ms, "used": row.used, "peak_60s": row.peak_60s,
                "n_429": row.n_429, "dropped": row.dropped,
            }
            for row in rows
        ],
    }  # fmt: skip
