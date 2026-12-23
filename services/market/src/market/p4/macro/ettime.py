"""日程页上的时间写法 → UTC 毫秒。时区换算只用标准库 `zoneinfo`，夏令时由时区数据决定。

解析函数认不出就返回 None，由调用方决定跳过还是报错；不替数据源猜时区或时刻。
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time
from typing import Final
from zoneinfo import ZoneInfo

__all__ = [
    "iso_to_utc_ms",
    "local_date",
    "local_to_utc_ms",
    "month_number",
    "parse_clock",
    "parse_us_date",
]

_MS_PER_S: Final = 1000
_HOURS_HALF_DAY: Final = 12
_MONTH_KEY_LEN: Final = 3
_MONTHS: Final = (
    "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec",
)  # fmt: skip
_MONTH_NAMES: Final = (
    "january", "february", "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december",
)  # fmt: skip
_CLOCK_RE: Final = re.compile(r"(\d{1,2}):([0-5]\d)\s*([ap])\.?m\b\.?", re.IGNORECASE)
_US_DATE_RE: Final = re.compile(r"([A-Za-z]{3,9})\.?\s+(\d{1,2}),\s*(\d{4})")


def _to_ms(moment: datetime) -> int:
    return int(moment.timestamp()) * _MS_PER_S


def local_to_utc_ms(local: datetime, tz: ZoneInfo) -> int:
    """某时区的墙上时间 → UTC 毫秒。

    秋季回拨时重复出现的时刻取第一次（夏令时那次）。

    Raises:
        ValueError: `local` 带了时区，或该墙上时间因春季拨快而不存在。
    """
    if local.tzinfo is not None:
        raise ValueError(f"local 不能自带时区: {local.isoformat()}")
    utc = local.replace(tzinfo=tz).astimezone(UTC)
    if utc.astimezone(tz).replace(tzinfo=None) != local:
        raise ValueError(f"{tz.key} 不存在这个本地时刻: {local.isoformat()}")
    return _to_ms(utc)


def local_date(ts_ms: int, tz: ZoneInfo) -> date:
    """UTC 毫秒在某时区的日期。"""
    return datetime.fromtimestamp(ts_ms / _MS_PER_S, tz).date()


def month_number(text: str) -> int | None:
    """英文月份名 → 1–12；接受全称与三个字母以上的缩写（"Sept."、"Apr"），认不出为 None。"""
    word = text.strip().rstrip(".").casefold()
    if len(word) < _MONTH_KEY_LEN or word[:_MONTH_KEY_LEN] not in _MONTHS:
        return None
    index = _MONTHS.index(word[:_MONTH_KEY_LEN])
    return index + 1 if _MONTH_NAMES[index].startswith(word) else None


def parse_clock(text: str) -> time | None:
    """12 小时制时刻（"2:00 p.m."、"08:30 AM"）；认不出为 None。"""
    match = _CLOCK_RE.search(text)
    if match is None:
        return None
    hour, minute = int(match[1]), int(match[2])
    if not 1 <= hour <= _HOURS_HALF_DAY:
        return None
    afternoon = match[3].casefold() == "p"
    return time(hour % _HOURS_HALF_DAY + (_HOURS_HALF_DAY if afternoon else 0), minute)


def parse_us_date(text: str) -> date | None:
    """美式日期（"Jan. 13, 2027"）；只有月份与年份、或日期不存在时为 None。"""
    match = _US_DATE_RE.search(text)
    if match is None:
        return None
    month = month_number(match[1])
    if month is None:
        return None
    try:
        return date(int(match[3]), month, int(match[2]))
    except ValueError:
        return None


def iso_to_utc_ms(value: object) -> int | None:
    """带时区偏移的 ISO 8601 文本 → UTC 毫秒；不是文本、格式不对或没带时区为 None。"""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return None if moment.tzinfo is None else _to_ms(moment)
