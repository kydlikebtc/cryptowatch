"""日度序列的公共口径：`ts` 是那个 UTC 日的起点，可得时刻 = 日末 + 发布延迟。"""

from __future__ import annotations

from collections.abc import Mapping

from quant.series import DAY_MS, Point
from research.collectors.base import Page

__all__ = ["daily_page"]


def daily_page(values: Mapping[int, float], *, start_ms: int, end_ms: int, delay_ms: int) -> Page:
    """`{日起点: 值}` → 最后一页。

    可得时刻晚于 `end_ms` 的那一天还没走完或还没发布，值仍会变，不输出，下次再取。
    """
    points = tuple(
        Point(day_ms, day_ms + DAY_MS + delay_ms, values[day_ms], None)
        for day_ms in sorted(values)
        if start_ms <= day_ms and day_ms + DAY_MS + delay_ms <= end_ms
    )
    return Page((), points, None)
