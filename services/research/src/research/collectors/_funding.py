"""已结算费率 → 8 小时等效费率（%）。

各所接口只给「结算时刻 + 当期费率」，当期有多长由相邻结算时刻推断（见 `research._settle`），所以每页
都要多取一段前文（`LOOKBACK_MS`），前文只用来推断间隔、不输出。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

from common.logging import get_logger
from quant.series import DAY_MS, MINUTE_MS, Point
from research._settle import settlement_intervals_h
from research.collectors.base import Page

__all__ = ["LOOKBACK_MS", "settled_page"]

_log = get_logger(__name__)

LOOKBACK_MS: Final = DAY_MS
"""前文长度：8 小时结算时至少含两次结算。"""
_EQUIV_H: Final = 8
_PCT: Final = 100.0


def settled_page(
    what: str,
    settled: Iterable[tuple[int, float]],
    *,
    start_ms: int,
    end_ms: int,
    known_until_ms: int,
) -> Page:
    """把一页原始记录（含前文）换成点。

    结算时刻截到整分钟：各所的时间戳带几毫秒到几百毫秒的抖动，名义结算时刻就是整点。

    Args:
        settled: （结算时刻，当期费率小数），任意顺序。
        start_ms / end_ms: 请求区间 `[start_ms, end_ms)`。
        known_until_ms: 这页响应保证完整的右端（不含）；达到 `end_ms` 即为最后一页。
    """
    rows = sorted({ts // MINUTE_MS * MINUTE_MS: rate for ts, rate in settled}.items())
    rows = [(ts, rate) for ts, rate in rows if ts < min(known_until_ms, end_ms)]
    intervals = settlement_intervals_h([ts for ts, _ in rows])
    points: list[Point] = []
    unknown: list[int] = []
    for (ts_ms, rate), interval_h in zip(rows, intervals, strict=True):
        if ts_ms < start_ms:
            continue
        if interval_h is None:
            unknown.append(ts_ms)
            continue
        points.append(Point(ts_ms, ts_ms, rate * _PCT * _EQUIV_H / interval_h, None))
    next_ms = None if known_until_ms >= end_ms else known_until_ms
    if unknown:
        _log.warning("funding_interval_unknown", series=what, ts_ms=unknown[:5],
                     count=len(unknown), last_page=next_ms is None)  # fmt: skip
        # 末尾那条要等下一次结算才分得清间隔：不输出，下一页（或下一次运行）从它重新取。
        if next_ms is not None and unknown[-1] == rows[-1][0] and unknown[-1] > start_ms:
            next_ms = unknown[-1]
    return Page((), tuple(points), next_ms)
