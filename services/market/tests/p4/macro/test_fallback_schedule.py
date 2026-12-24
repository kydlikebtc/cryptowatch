"""锁住兜底表里劳工统计局的 36 行（非农、CPI、PPI 各 12 行）。

日期逐行抄自官方统计政策部门的 2027 年发布日程原文（见表里的 `source_url`）。改这张表必须先对照新的
官方原文，再同时改这里——只改一边会失败。北京时间是**另外手写**的期望值，不用被测代码换算。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from typing import Final, get_args

import pytest

from contract.macro import MacroEventKind
from market.p4.macro.calendar import build_calendar, fallback_entries
from market.p4.macro.ruleset import FallbackRow, MacroV2Rules, load_calendar_fallback

BEIJING: Final = timezone(timedelta(hours=8))
SOURCE: Final = (
    "https://statspolicy.gov/assets/fcsm/files/docs/OMB_pfei_schedule_release_dates_cy2027.pdf"
)
# (月, 日) 按月份顺序：第 n 个是 n 月公布的那一次
DATES: Final[dict[str, tuple[int, ...]]] = {
    "nfp": (8, 5, 5, 2, 7, 4, 2, 6, 3, 8, 5, 3),
    "cpi": (13, 11, 10, 13, 12, 10, 14, 11, 14, 14, 10, 10),
    "ppi": (14, 12, 12, 14, 13, 11, 15, 10, 10, 15, 12, 15),
}
# 2027 年美国夏令时：3 月 14 日至 11 月 7 日
DST: Final = (date(2027, 3, 14), date(2027, 11, 7))


def _rows(kind: str) -> list[FallbackRow]:
    return [row for row in load_calendar_fallback() if row.kind == kind]


@pytest.mark.parametrize("kind", ["nfp", "cpi", "ppi"])
def test_twelve_rows_match_the_official_schedule(kind: str) -> None:
    rows = _rows(kind)
    assert [row.local_time for row in rows] == [
        f"2027-{month:02d}-{day:02d}T08:30" for month, day in enumerate(DATES[kind], start=1)
    ]
    for row in rows:
        assert (row.tz, row.source_url, row.tentative) == ("America/New_York", SOURCE, False)
        assert row.verified_at is not None
        assert row.verified_at.astimezone(UTC).date() == date(2026, 12, 24)


@pytest.mark.parametrize("kind", ["nfp", "cpi", "ppi"])
def test_beijing_time_follows_us_daylight_saving(kind: str) -> None:
    for row in _rows(kind):
        beijing = datetime.fromtimestamp(row.ts_ms / 1000, BEIJING)
        summer = DST[0] <= beijing.date() < DST[1]
        assert beijing.strftime("%H:%M") == ("20:30" if summer else "21:30"), row.local_time
        assert beijing.date().isoformat() == row.local_time[:10]  # 公布日在北京也是同一天


@pytest.mark.parametrize(
    ("kind", "beijing"),
    [("nfp", "2027-01-08T21:30:00+08:00"), ("cpi", "2027-01-13T21:30:00+08:00"),
     ("ppi", "2027-01-14T21:30:00+08:00"), ("cpi", "2027-04-13T20:30:00+08:00"),
     ("nfp", "2027-11-05T20:30:00+08:00"), ("cpi", "2027-11-10T21:30:00+08:00")],
)  # fmt: skip
def test_known_moments(kind: str, beijing: str) -> None:
    moment = int(datetime.fromisoformat(beijing).timestamp() * 1000)
    assert moment in {row.ts_ms for row in _rows(kind)}


def test_every_row_says_when_it_was_checked() -> None:
    rows = load_calendar_fallback()
    assert all(row.verified_at is not None for row in rows)
    assert {row.kind for row in rows} == set(get_args(MacroEventKind))
    assert [row.ts_ms for row in rows] == sorted(row.ts_ms for row in rows)


def test_a_full_year_fits_the_block(rules: MacroV2Rules) -> None:
    """六类事件都排上以后，任何一天往后看 45 天都不会超过条数上限（超了会悄悄丢掉最远的）。"""
    entries = fallback_entries(load_calendar_fallback())
    start = datetime(2026, 12, 25, tzinfo=UTC)
    roomy = rules.calendar.model_copy(update={"max_events": 99})
    for day in range(371):
        now_ms = int((start + timedelta(days=day)).timestamp() * 1000)
        shown = build_calendar([], entries, now_ms, roomy).events
        assert len(shown) <= rules.calendar.max_events, (day, len(shown))
