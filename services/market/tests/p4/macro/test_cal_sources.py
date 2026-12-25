"""三个官方日程来源：用录制（劳工统计局为构造）的响应回放。"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest
import respx

from common.clock import FixedClock
from market.config import Settings
from market.p4.macro.cal_bea import BeaCalendar, build_bea, parse_release_dates
from market.p4.macro.cal_bls import BlsCalendar, build_bls, parse_schedule
from market.p4.macro.cal_fed import (
    FedCalendar,
    build_fed,
    parse_fomc_page,
    parse_statement_times,
)
from market.p4.macro.calendar import CalendarFeed
from market.p4.macro.ruleset import MacroV2Rules
from market.p4.macro.transport import MacroHttp, NotConnectedError
from netkit import CollectorError, HttpStatusError, ResponseFormatError

BEA_URL = "https://apps.bea.gov/API/signup/release_dates.json"
FED_PAGE = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
FED_JSON = "https://www.federalreserve.gov/json/calendar.json"
BLS = "https://www.bls.gov/schedule/news_release"
DAY_S = 86_400


def _utc(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp() * 1000)


def _times(feed: CalendarFeed, kind: str) -> list[int]:
    return [e.ts_ms for e in feed.entries if e.kind == kind]


@pytest.fixture
def deps(settings: Settings, clock: FixedClock, fake_sleep: Any) -> MacroHttp:
    return MacroHttp(settings, clock, fake_sleep)


# ------------------------------------------------------------------ 经济分析局
@pytest.fixture
async def bea(deps: MacroHttp) -> Any:
    built = build_bea(deps, cycle_s=DAY_S)
    yield built
    await built.aclose()


@respx.mock
async def test_bea_feed(bea: BeaCalendar, load_json: Any, now_ms: int) -> None:
    route = respx.get(BEA_URL).respond(json=load_json("bea", "release_dates.json"))
    feed = await bea.fetch()
    assert route.call_count == 1
    assert (feed.source, feed.kinds, feed.fetched_ms) == ("bea", frozenset({"gdp", "pce"}), now_ms)
    future = [t for t in _times(feed, "gdp") if t > now_ms]
    assert future[:4] == [
        _utc("2026-12-23T13:30"),
        _utc("2027-01-28T13:30"),
        _utc("2027-02-25T13:30"),
        _utc("2027-03-31T12:30"),  # 夏令时之后，同一个当地 08:30
    ]
    assert not any(e.tentative for e in feed.entries)
    assert bea.health().source == "bea.rest"
    assert bea.health().ok is True


def test_bea_skips_bad_dates_and_reports_missing_release() -> None:
    body = {
        "Gross Domestic Product": {
            "release_dates": ["2027-01-28T13:30:00", None, "2027-02-25T13:30:00+00:00"]
        },
        "file_last_updated": "2026-12-10",
    }
    parsed = parse_release_dates(body)
    assert parsed == {"gdp": (_utc("2027-02-25T13:30"),)}


@pytest.mark.parametrize("body", [{}, [], {"Gross Domestic Product": []}, {"x": 1}])
def test_bea_unusable_body(body: Any) -> None:
    with pytest.raises(ResponseFormatError):
        parse_release_dates(body)


# ------------------------------------------------------------------ 美联储
@pytest.fixture
async def fed(deps: MacroHttp, rules: MacroV2Rules) -> Any:
    built = build_fed(deps, rules.calendar, cycle_s=DAY_S)
    yield built
    await built.aclose()


def test_fomc_page(load_text: Any) -> None:
    days = parse_fomc_page(load_text("fed", "fomccalendars.htm"))
    assert [d for d in days if d.year == 2027] == [
        date(2027, 1, 27), date(2027, 3, 17), date(2027, 4, 28), date(2027, 6, 9),
        date(2027, 7, 28), date(2027, 9, 15), date(2027, 10, 27), date(2027, 11, 17),
    ]  # fmt: skip
    assert len([d for d in days if d.year == 2026]) == 8
    # 跨月会议取后一个月；书面表决（notation vote）不是议息会议，不收。
    assert {date(2024, 5, 1), date(2023, 2, 1), date(2023, 11, 1)} <= set(days)
    assert date(2025, 8, 22) not in days
    assert date(2025, 12, 10) in days


def _panel(rows: str) -> str:
    return f'<div><h4><a id="1">2027 FOMC Meetings</a></h4>{rows}</div>'


def _row(month: str, day: str) -> str:
    return (
        f'<div class="fomc-meeting"><div class="fomc-meeting__month c"><b>{month}</b></div>'
        f'<div class="c fomc-meeting__date">{day}</div></div>'
    )


def test_fomc_page_edge_rows() -> None:
    page = _panel(
        _row("January", "26-27")
        + _row("March", "17")  # 单日会议
        + _row("April", "30-1")  # 只写了一个月份却跨月：说不清，不收
        + _row("Smarch", "1-2")
        + _row("June", "8-9* (cancelled)")
        + _row("June", "TBD")
        + _row("Feb/Mar", "31-32")
    )
    assert parse_fomc_page(page) == (date(2027, 1, 27), date(2027, 3, 17))


def test_fomc_page_without_meetings() -> None:
    with pytest.raises(ResponseFormatError, match="会议"):
        parse_fomc_page("<html><h4>2027 FOMC Meetings</h4></html>")
    with pytest.raises(ResponseFormatError, match="文字"):
        parse_fomc_page({"a": 1})
    # 没有年份标题的行不知道属于哪一年，一律不收。
    with pytest.raises(ResponseFormatError):
        parse_fomc_page(_row("January", "26-27"))


def test_statement_times(load_json: Any) -> None:
    times = parse_statement_times(load_json("fed", "calendar.json"))
    assert times[date(2026, 12, 9)].isoformat() == "14:00:00"
    assert date(2026, 12, 30) not in times  # 纪要公布不是会议
    assert max(times) == date(2026, 12, 9)


def test_statement_times_skips_bad_rows() -> None:
    good = {"type": "FOMC", "title": " FOMC meeting ", "month": "2027-01", "days": "27"}
    body = {
        "events": [
            good | {"time": "1:00 p.m."},
            good | {"days": "28", "time": ""},
            good | {"days": "31, 1", "time": "2:00 p.m."},
            good | {"month": "2027-02", "days": "30", "time": "2:00 p.m."},
            "junk",
            {},
        ]
    }
    assert parse_statement_times(body) == {date(2027, 1, 27): parse_time("13:00")}
    with pytest.raises(ResponseFormatError):
        parse_statement_times({"events": None})


def parse_time(text: str) -> Any:
    return datetime.strptime(text, "%H:%M").time()


@respx.mock
async def test_fed_feed(fed: FedCalendar, load_text: Any, now_ms: int) -> None:
    respx.get(FED_PAGE).respond(
        content=load_text("fed", "fomccalendars.htm").encode(), content_type="text/html"
    )
    respx.get(FED_JSON).respond(
        content=load_text("fed", "calendar.json").encode(), content_type="application/json"
    )
    feed = await fed.fetch()
    assert (feed.source, feed.kinds) == ("fed", frozenset({"fomc"}))
    future = [e for e in feed.entries if e.ts_ms > now_ms]
    # 美东 14:00：冬令时是 19:00 UTC，夏令时是 18:00 UTC。
    assert [e.ts_ms for e in future][:3] == [
        _utc("2027-01-27T19:00"), _utc("2027-03-17T18:00"), _utc("2027-04-28T18:00"),
    ]  # fmt: skip
    assert future[-1].ts_ms == _utc("2027-11-17T19:00")
    assert all(e.tentative for e in future)
    # 已列进官方逐日日历的会议不再是暂定的。
    confirmed = [e for e in feed.entries if e.ts_ms == _utc("2026-12-09T19:00")]
    assert [e.tentative for e in confirmed] == [False]
    assert fed.health().source == "fed.web"


@respx.mock
async def test_fed_survives_without_the_undocumented_json(
    fed: FedCalendar, load_text: Any, now_ms: int
) -> None:
    respx.get(FED_PAGE).respond(
        content=load_text("fed", "fomccalendars.htm").encode(), content_type="text/html"
    )
    respx.get(FED_JSON).respond(404)
    feed = await fed.fetch()
    assert all(e.tentative for e in feed.entries)
    assert min(e.ts_ms for e in feed.entries if e.ts_ms > now_ms) == _utc("2027-01-27T19:00")


@respx.mock
async def test_fed_uses_the_official_time_when_given(fed: FedCalendar) -> None:
    respx.get(FED_PAGE).respond(html=_panel(_row("January", "26-27") + _row("March", "16-17*")))
    row = {"type": "FOMC", "title": "FOMC Meeting", "month": "2027-01", "days": "27"}
    respx.get(FED_JSON).respond(json={"events": [row | {"time": "1:00 p.m."}]})
    feed = await fed.fetch()
    assert [(e.ts_ms, e.tentative) for e in feed.entries] == [
        (_utc("2027-01-27T18:00"), False),
        (_utc("2027-03-17T18:00"), True),
    ]


@respx.mock
async def test_fed_logs_a_meeting_only_the_json_knows(
    fed: FedCalendar, caplog: pytest.LogCaptureFixture
) -> None:
    respx.get(FED_PAGE).respond(html=_panel(_row("January", "26-27")))
    row = {"type": "FOMC", "title": "FOMC Meeting", "month": "2027-02", "days": "3"}
    respx.get(FED_JSON).respond(json={"events": [row | {"time": "2:00 p.m."}]})
    feed = await fed.fetch()
    assert len(feed.entries) == 1  # 以会议日历页为准
    assert "fomc_dates_disagree" in caplog.messages


@respx.mock
async def test_fed_page_failure_fails_the_source(fed: FedCalendar) -> None:
    respx.get(FED_PAGE).respond(503)
    with pytest.raises(CollectorError):
        await fed.fetch()


# ------------------------------------------------------------------ 劳工统计局
CONTACT = "ops@example.test"


@pytest.fixture
async def bls(deps: MacroHttp, rules: MacroV2Rules) -> Any:
    built = build_bls(deps, rules.calendar, contact=CONTACT, cycle_s=DAY_S)
    yield built
    await built.aclose()


def _mock_bls(load_text: Any, **overrides: httpx.Response) -> dict[str, respx.Route]:
    routes = {}
    for name in ("cpi", "empsit", "ppi"):
        page = httpx.Response(200, html=load_text("bls", f"{name}.htm"))
        routes[name] = respx.get(f"{BLS}/{name}.htm").mock(return_value=overrides.get(name, page))
    return routes


@respx.mock
async def test_bls_feed(bls: BlsCalendar, load_text: Any) -> None:
    routes = _mock_bls(load_text)
    feed = await bls.fetch()
    assert (feed.source, feed.kinds) == ("bls", frozenset({"cpi", "nfp", "ppi"}))
    assert _times(feed, "cpi")[:3] == [
        _utc("2027-01-13T13:30"), _utc("2027-02-11T13:30"), _utc("2027-03-10T13:30"),
    ]  # fmt: skip
    assert _times(feed, "cpi")[3] == _utc("2027-04-13T12:30")  # 夏令时
    assert _times(feed, "nfp")[-1] == _utc("2027-12-03T13:30")
    for route in routes.values():
        assert route.call_count == 1
        assert route.calls.last.request.headers["User-Agent"].endswith(f"({CONTACT})")


@respx.mock
async def test_bls_one_page_failing_keeps_the_others(bls: BlsCalendar, load_text: Any) -> None:
    _mock_bls(load_text, ppi=httpx.Response(500), cpi=httpx.Response(200, html="<p>改版了</p>"))
    feed = await bls.fetch()
    assert feed.kinds == {"nfp"}


@respx.mock
async def test_bls_all_pages_denied(bls: BlsCalendar, load_text: Any) -> None:
    denied = httpx.Response(403, html="<h2>Access Denied</h2>")
    _mock_bls(load_text, cpi=denied, empsit=denied, ppi=denied)
    with pytest.raises(HttpStatusError):
        await bls.fetch()


@pytest.mark.parametrize("answered", ["cpi", "empsit", "ppi"])
@respx.mock
async def test_bls_reports_the_page_that_was_answered(
    bls: BlsCalendar, load_text: Any, answered: str
) -> None:
    """三页里有一页对方回应过，就已经用掉额度：不能报成「没连上」，否则会被很快重试。"""
    for name, route in _mock_bls(load_text).items():
        if name == answered:
            route.mock(return_value=httpx.Response(403))
        else:
            route.mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(HttpStatusError):
        await bls.fetch()


@respx.mock
async def test_bls_with_no_network_at_all(bls: BlsCalendar, load_text: Any) -> None:
    for route in _mock_bls(load_text).values():
        route.mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(NotConnectedError):
        await bls.fetch()


@pytest.mark.parametrize("contact", ["", "CHANGE_ME", "nobody"])
def test_bls_cannot_be_built_without_a_contact(
    deps: MacroHttp, rules: MacroV2Rules, contact: str
) -> None:
    with pytest.raises(ValueError, match="MARKET_HTTP_CONTACT"):
        build_bls(deps, rules.calendar, contact=contact, cycle_s=DAY_S)


def test_schedule_rows_need_both_date_and_time(rules: MacroV2Rules) -> None:
    page = (
        "<table><tr><th>Release Time</th><th>Release Date</th></tr>"
        "<tr><td>08:30 AM</td><td>Jan. 13, 2027</td></tr>"
        "<tr><td></td><td>Feb. 11, 2027</td></tr></table>"
    )
    assert parse_schedule(page, rules.calendar.zone) == (_utc("2027-01-13T13:30"),)
    with pytest.raises(ResponseFormatError):
        parse_schedule("<table><tr><td>Feb. 11, 2027</td></tr></table>", rules.calendar.zone)
    with pytest.raises(ResponseFormatError):
        parse_schedule({"json": 1}, rules.calendar.zone)
