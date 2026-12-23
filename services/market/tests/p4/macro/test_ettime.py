"""本地时间 → UTC：夏令时切换前后、不存在与重复的本地时刻、日程页上的时间写法。"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from market.p4.macro.ettime import (
    iso_to_utc_ms,
    local_date,
    local_to_utc_ms,
    month_number,
    parse_clock,
    parse_us_date,
)

NEW_YORK = ZoneInfo("America/New_York")


def _utc(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp() * 1000)


@pytest.mark.parametrize(
    ("local", "utc"),
    [
        # 2027 年美国夏令时：3 月 14 日 02:00 开始，11 月 7 日 02:00 结束。
        ("2027-03-12T08:30", "2027-03-12T13:30"),
        ("2027-03-13T14:00", "2027-03-13T19:00"),
        ("2027-03-14T14:00", "2027-03-14T18:00"),
        ("2027-03-15T08:30", "2027-03-15T12:30"),
        ("2027-11-05T08:30", "2027-11-05T12:30"),
        ("2027-11-06T14:00", "2027-11-06T18:00"),
        ("2027-11-07T14:00", "2027-11-07T19:00"),
        ("2027-11-08T08:30", "2027-11-08T13:30"),
    ],
)
def test_new_york_offsets_around_dst_switch(local: str, utc: str) -> None:
    assert local_to_utc_ms(datetime.fromisoformat(local), NEW_YORK) == _utc(utc)


def test_nonexistent_local_time_is_rejected() -> None:
    with pytest.raises(ValueError, match="不存在"):
        local_to_utc_ms(datetime(2027, 3, 14, 2, 30), NEW_YORK)


def test_ambiguous_local_time_takes_the_first() -> None:
    # 11 月 7 日 01:30 出现两次，取夏令时那次（UTC 05:30）。
    assert local_to_utc_ms(datetime(2027, 11, 7, 1, 30), NEW_YORK) == _utc("2027-11-07T05:30")


def test_aware_input_is_a_programming_error() -> None:
    with pytest.raises(ValueError, match="时区"):
        local_to_utc_ms(datetime(2027, 1, 1, tzinfo=UTC), NEW_YORK)


def test_local_date_follows_the_zone_not_utc() -> None:
    # UTC 已是 28 日凌晨，纽约仍是 27 日。
    assert local_date(_utc("2027-01-28T02:00"), NEW_YORK) == date(2027, 1, 27)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2:00 p.m.", time(14, 0)),
        ("08:30 AM", time(8, 30)),
        ("8:30 a.m. ET", time(8, 30)),
        ("12:00 p.m.", time(12, 0)),
        ("12:15 AM", time(0, 15)),
        (" 10:00 AM ", time(10, 0)),
        ("13:00 PM", None),
        ("0:30 AM", None),
        ("2:75 p.m.", None),
        ("noon", None),
        ("", None),
    ],
)
def test_parse_clock(text: str, expected: time | None) -> None:
    assert parse_clock(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Jan. 13, 2027", date(2027, 1, 13)),
        ("January 13, 2027", date(2027, 1, 13)),
        ("Sept. 04, 2026", date(2026, 9, 4)),
        ("May 12, 2027", date(2027, 5, 12)),
        ("December 2026", None),
        ("Feb. 30, 2027", None),
        ("Smarch 13, 2027", None),
        ("08:30 AM", None),
    ],
)
def test_parse_us_date(text: str, expected: date | None) -> None:
    assert parse_us_date(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [("January", 1), ("Apr", 4), ("Sept.", 9), ("DEC", 12), ("Ja", None), ("Foo", None)],
)
def test_month_number(text: str, expected: int | None) -> None:
    assert month_number(text) == expected


def test_iso_requires_an_offset() -> None:
    assert iso_to_utc_ms("2027-03-31T12:30:00+00:00") == _utc("2027-03-31T12:30")
    assert iso_to_utc_ms("2027-03-31T08:30:00-04:00") == _utc("2027-03-31T12:30")
    assert iso_to_utc_ms("2027-03-31T12:30:00") is None  # 没带时区就不猜
    assert iso_to_utc_ms("March 31") is None
    assert iso_to_utc_ms(None) is None
