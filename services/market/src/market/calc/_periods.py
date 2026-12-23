"""UTC 周期切分（规格 3.3）：日 = 自然日，周 = 周一 00:00 起，月 = 每月 1 日 00:00 起。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

from contract import VpPeriod

__all__ = ["DAY_MS", "MINUTE_MS", "Period", "period_start", "recent_periods"]

MINUTE_MS: Final = 60_000
DAY_MS: Final = 86_400_000
_WEEK_DAYS: Final = 7
# 1970-01-01 是周四：日序号 + 3 后对 7 取余，周一为 0。
_EPOCH_WEEKDAY_OFFSET: Final = 3


@dataclass(frozen=True, slots=True)
class Period:
    """一个周期，左闭右开 `[start_ms, end_ms)`，两端都落在 UTC 零点。"""

    kind: VpPeriod
    start_ms: int
    end_ms: int


def _month_start(ts_ms: int) -> int:
    moment = datetime.fromtimestamp(ts_ms / 1000, tz=UTC)
    first = datetime(moment.year, moment.month, 1, tzinfo=UTC)
    return int(first.timestamp()) * 1000


def _next_month_start(start_ms: int) -> int:
    # 月初加 32 天必落在下个月，再取那个月的月初。
    after = datetime.fromtimestamp(start_ms / 1000, tz=UTC) + timedelta(days=32)
    return _month_start(int(after.timestamp()) * 1000)


def period_start(kind: VpPeriod, ts_ms: int) -> int:
    """`ts_ms` 所在周期的起点（UTC 毫秒）。"""
    day = ts_ms // DAY_MS
    if kind == "day":
        return day * DAY_MS
    if kind == "week":
        return (day - (day + _EPOCH_WEEKDAY_OFFSET) % _WEEK_DAYS) * DAY_MS
    return _month_start(ts_ms)


def _period_end(kind: VpPeriod, start_ms: int) -> int:
    if kind == "day":
        return start_ms + DAY_MS
    if kind == "week":
        return start_ms + _WEEK_DAYS * DAY_MS
    return _next_month_start(start_ms)


def recent_periods(kind: VpPeriod, now_ms: int, history: int) -> tuple[Period, ...]:
    """当前周期加之前 `history` 个完整周期，新的在前：下标即 `age_periods`（0 为当前）。"""
    start = period_start(kind, now_ms)
    out = [Period(kind, start, _period_end(kind, start))]
    for _ in range(history):
        end = start
        start = period_start(kind, end - 1)
        out.append(Period(kind, start, end))
    return tuple(out)
