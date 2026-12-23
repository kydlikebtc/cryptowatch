"""`status` 命令的内容：每条序列的覆盖范围、缺口与落后多久，不联网。"""

from __future__ import annotations

import datetime as dt
from typing import Final

from common.logging import get_logger
from quant.series import HOUR_MS
from research.storage._coverage import Gap, gaps_of
from research.storage.engine import ResearchStore
from research.storage.series import SeriesCoverage

__all__ = ["coverage_pct", "log_coverage"]

_log = get_logger(__name__)
_LISTED_GAPS: Final = 5
"""每条序列最多列出几段缺口，按缺的格数从多到少。"""


def _iso(ts_ms: int | None) -> str | None:
    if ts_ms is None:
        return None
    return dt.datetime.fromtimestamp(ts_ms / 1000, dt.UTC).strftime("%Y-%m-%dT%H:%MZ")


def coverage_pct(row: SeriesCoverage) -> float | None:
    """首末时刻之间实有格数的占比，%；说不清应有多少格的序列为 None。"""
    if row.missing is None or row.rows == 0:
        return None
    return round(100 * row.rows / (row.rows + row.missing), 3)


def _described(gap: Gap) -> str:
    return f"{_iso(gap.from_ms)} 至 {_iso(gap.to_ms)}（缺 {gap.missing} 格）"


def log_coverage(store: ResearchStore, symbol: str, now_ms: int) -> tuple[SeriesCoverage, ...]:
    """每条序列打一条日志，返回同样的内容。

    Raises:
        StorageError: 读库失败。
    """
    rows = store.series.coverage(symbol)
    for row in rows:
        gaps = sorted(gaps_of(store.engine, symbol, row.key), key=lambda gap: -gap.missing)
        lag_ms = None if row.last_ms is None else now_ms - row.last_ms
        largest = row.largest_gap_ms
        _log.info(
            "series_coverage",
            symbol=symbol,
            series=row.key,
            rows=row.rows,
            first=_iso(row.first_ms),
            last=_iso(row.last_ms),
            lag_h=None if lag_ms is None else round(lag_ms / HOUR_MS, 1),
            missing=row.missing,
            coverage_pct=coverage_pct(row),
            largest_gap_h=None if largest is None else largest / HOUR_MS,
            gap_count=len(gaps),
            largest_gaps=[_described(gap) for gap in gaps[:_LISTED_GAPS]],
        )
    if not rows:
        _log.warning("series_coverage_empty", symbol=symbol, hint="先运行 backfill")
    return rows
