"""日历合并：在线优先、兜底补缺、两者不一致以在线为准并告警。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import pytest

from market.p4.macro.calendar import (
    CalendarEntry,
    CalendarFeed,
    build_calendar,
    compare_with_fallback,
    fallback_entries,
)
from market.p4.macro.ruleset import CalendarRules, MacroV2Rules, load_calendar_fallback

HOUR_MS = 3_600_000
NOW = datetime(2027, 1, 20, 12, 0, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)


def _at(days: float) -> int:
    return NOW_MS + int(days * 24 * HOUR_MS)


def _entry(kind: str, days: float, **kwargs: object) -> CalendarEntry:
    return CalendarEntry(kind=kind, ts_ms=_at(days), **kwargs)  # type: ignore[arg-type]


def _feed(*entries: CalendarEntry, age_h: float = 1, source: str = "bea") -> CalendarFeed:
    return CalendarFeed(
        source=source,
        kinds=frozenset(e.kind for e in entries),
        entries=entries,
        fetched_ms=NOW_MS - int(age_h * HOUR_MS),
    )


@pytest.fixture
def calendar_rules(rules: MacroV2Rules) -> CalendarRules:
    return rules.calendar


def test_online_entries_are_verified(calendar_rules: CalendarRules) -> None:
    view = build_calendar([_feed(_entry("pce", 3), _entry("gdp", 3))], [], NOW_MS, calendar_rules)
    # 同一时刻按规则里的顺序排（PCE 在前），顺序固定才不会让块内容来回变。
    assert [e.kind for e in view.events] == ["pce", "gdp"]
    first = view.events[0]
    assert (first.verified, first.verified_ms) == (True, NOW_MS - HOUR_MS)
    assert (first.title, first.source) == ("个人消费支出价格指数", "美国经济分析局")
    assert first.id == "pce-2027-01-23"
    assert (view.unverified, view.table_only) == ((), ())
    assert set(view.missing) == {"fomc", "cpi", "nfp", "ppi"}


def test_fallback_is_used_per_kind_and_marked(calendar_rules: CalendarRules) -> None:
    fallback = [
        _entry("pce", 4, title="兜底标题"),
        _entry("cpi", 5, title="兜底标题", verified_ms=123),
        _entry("nfp", 6),
    ]
    view = build_calendar([_feed(_entry("pce", 3))], fallback, NOW_MS, calendar_rules)
    assert [(e.kind, e.verified, e.verified_ms, e.title) for e in view.events] == [
        ("pce", True, NOW_MS - HOUR_MS, "个人消费支出价格指数"),
        ("cpi", False, 123, "兜底标题"),
        ("nfp", False, None, "非农就业"),
    ]
    # 兜底表里核对过的与从未核对过的分开：只有后者算「未校验」
    assert (view.unverified, view.table_only) == (("nfp",), ("cpi",))


def test_expired_feed_falls_back(calendar_rules: CalendarRules) -> None:
    fallback = [_entry("pce", 4)]
    fresh = build_calendar([_feed(_entry("pce", 3), age_h=36)], fallback, NOW_MS, calendar_rules)
    assert fresh.events[0].verified is True
    expired = build_calendar(
        [_feed(_entry("pce", 3), age_h=36.01)], fallback, NOW_MS, calendar_rules
    )
    assert [(e.ts_ms, e.verified) for e in expired.events] == [(_at(4), False)]


def test_online_without_future_dates_does_not_hide_the_fallback(
    calendar_rules: CalendarRules,
) -> None:
    # 年底官方页还没列下一年：在线结果全是过去的日期，等于没有信息。
    view = build_calendar([_feed(_entry("cpi", -5))], [_entry("cpi", 9)], NOW_MS, calendar_rules)
    assert [(e.kind, e.verified) for e in view.events] == [("cpi", False)]


def test_newest_feed_wins(calendar_rules: CalendarRules) -> None:
    feeds = [_feed(_entry("pce", 3), age_h=1), _feed(_entry("pce", 9), age_h=20)]
    for order in (feeds, feeds[::-1]):
        view = build_calendar(order, [], NOW_MS, calendar_rules)
        assert [e.ts_ms for e in view.events] == [_at(3)]


def test_window_limit_and_order(calendar_rules: CalendarRules) -> None:
    entries = [_entry("pce", d) for d in (45.01, 45, 44, 1, 0, -1)]
    view = build_calendar([_feed(*entries)], [], NOW_MS, calendar_rules)
    # 刚好到点的不算「未来」，窗口右端含。
    assert [e.ts_ms for e in view.events] == [_at(1), _at(44), _at(45)]
    many = [_entry("pce", d) for d in range(1, 31)]
    capped = build_calendar([_feed(*many)], [], NOW_MS, calendar_rules)
    assert len(capped.events) == calendar_rules.max_events
    assert capped.events[-1].ts_ms == _at(12)


def test_same_day_duplicates_collapse(calendar_rules: CalendarRules) -> None:
    feed = _feed(_entry("gdp", 3), _entry("gdp", 3), _entry("gdp", 3.1))
    view = build_calendar([feed], [], NOW_MS, calendar_rules)
    assert [e.ts_ms for e in view.events] == [_at(3)]


def test_next_high_ignores_medium_events_and_the_window(calendar_rules: CalendarRules) -> None:
    feed = _feed(_entry("gdp", 1), _entry("fomc", 60, tentative=True))
    view = build_calendar([feed], [], NOW_MS, calendar_rules)
    assert [e.kind for e in view.events] == ["gdp"]
    assert view.next_high_ms == _at(60)  # 窗口外的也要给：因子只关心「下一个」
    assert build_calendar([], [], NOW_MS, calendar_rules).next_high_ms is None


def test_tentative_is_passed_through(calendar_rules: CalendarRules) -> None:
    feed = _feed(_entry("fomc", 7, tentative=True), _entry("cpi", 8))
    view = build_calendar([feed], [], NOW_MS, calendar_rules)
    assert [e.tentative for e in view.events] == [True, False]


def test_mismatch_is_reported_and_online_wins(
    calendar_rules: CalendarRules, caplog: pytest.LogCaptureFixture
) -> None:
    feed = _feed(_entry("fomc", 7), _entry("fomc", 50), _entry("fomc", 400), source="fed")
    fallback = [_entry("fomc", 7), _entry("fomc", 71), _entry("cpi", 9), _entry("fomc", -2)]
    found = compare_with_fallback(feed, fallback, NOW_MS, calendar_rules)
    assert len(found) == 1
    # 比兜底表最后一条还晚的在线条目不算不一致，只是兜底表还没更新到那么远。
    assert found[0].kind == "fomc"
    assert found[0].only_online == ("2027-03-11T07:00",)
    assert found[0].only_fallback == ("2027-04-01T08:00",)
    assert "calendar_fallback_mismatch" in caplog.messages
    view = build_calendar([feed], fallback, NOW_MS, calendar_rules)
    assert _at(71) not in [e.ts_ms for e in view.events]


def test_exhausted_fallback_is_reported(calendar_rules: CalendarRules) -> None:
    found = compare_with_fallback(_feed(_entry("pce", 3)), [], NOW_MS, calendar_rules)
    assert (found[0].only_online, found[0].only_fallback) == (("2027-01-23T07:00",), ())


def test_matching_schedules_are_quiet(calendar_rules: CalendarRules) -> None:
    feed = _feed(_entry("pce", 3), _entry("pce", 33))
    assert compare_with_fallback(feed, [_entry("pce", 3)], NOW_MS, calendar_rules) == ()


def test_packaged_fallback_converts_across_dst() -> None:
    entries = {(e.kind, e.ts_ms) for e in fallback_entries(load_calendar_fallback())}

    def utc(text: str) -> int:
        return int(datetime.fromisoformat(text + "+00:00").timestamp() * 1000)

    assert ("cpi", utc("2027-03-10T13:30")) in entries  # 夏令时开始前 4 天
    assert ("fomc", utc("2027-03-17T18:00")) in entries  # 开始后 3 天
    assert ("nfp", utc("2027-11-05T12:30")) in entries  # 结束前 2 天
    assert ("cpi", utc("2027-11-10T13:30")) in entries  # 结束后 3 天


def test_packaged_fallback_covers_a_year(
    fallback: Sequence[CalendarEntry], calendar_rules: CalendarRules
) -> None:
    for month in range(12):
        now = int((datetime(2026, 12, 24, tzinfo=UTC) + timedelta(days=28 * month)).timestamp())
        view = build_calendar([], fallback, now * 1000, calendar_rules)
        assert view.events, month
        assert all(not e.verified for e in view.events)  # verified 只指「本轮在线核对过」
        assert view.unverified == ()  # 但每一行都对照过官方原文
        assert set(view.table_only) == {e.kind for e in view.events}
