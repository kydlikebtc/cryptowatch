"""美联储议息会议日程：会议日历页给全年日期，逐日日历 JSON 补近期会议的具体时刻。

- `GET /monetarypolicy/fomccalendars.htm`：每年一个面板，标题「<年份> FOMC Meetings」，每次会议
  一行，月份在 `fomc-meeting__month`、日期在 `fomc-meeting__date`（"16-17*"；跨月写作
  "Apr/May" + "30-1"；"(notation vote)" 这类带括号说明的不是例会，不收）。
  页面注明：每次会议的日期在紧邻的上一次会议确认之前都是暂定的。
- `GET /json/calendar.json`：站内逐日日历背后的数据文件，**没有文档**，随时可能变，所以它只是
  锦上添花：拿不到或解析不了就按规则里的默认时刻（当地 14:00）并保持暂定。

公有领域内容，要求注明来源。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from datetime import date, datetime, time
from typing import Final

from common.clock import Clock
from common.logging import get_logger
from market.collectors.alt.parsing import as_list, as_mapping
from market.p4.macro.calendar import CalendarEntry, CalendarFeed
from market.p4.macro.ettime import local_date, local_to_utc_ms, month_number, parse_clock
from market.p4.macro.htmltext import element_texts
from market.p4.macro.ruleset import CalendarRules
from market.p4.macro.transport import GROUP, MacroHttp, build_macro_http
from netkit import CollectorError, HttpClient, ResponseFormatError, SourceHealth

__all__ = [
    "DEFAULT_BASE_URL",
    "SOURCE",
    "FedCalendar",
    "build_fed",
    "parse_fomc_page",
    "parse_statement_times",
]

_log = get_logger(__name__)

SOURCE: Final = "fed"
DEFAULT_BASE_URL: Final = "https://www.federalreserve.gov"
_PAGE_PATH: Final = "/monetarypolicy/fomccalendars.htm"
_JSON_PATH: Final = "/json/calendar.json"

_YEAR, _MONTH, _DAY = "year", "month", "day"
_HEADING_RE: Final = re.compile(r"(\d{4}) FOMC Meetings")
_DAYS_RE: Final = re.compile(r"(\d{1,2})(?:\s*[-–]\s*(\d{1,2}))?\s*\*?")
_YEAR_MONTH_RE: Final = re.compile(r"(\d{4})-(\d{2})")
_MEETING_TITLE: Final = "fomc meeting"
_FOMC_TYPE: Final = "FOMC"


def _pick(tag: str, attrs: Mapping[str, str]) -> str | None:
    if tag in ("h3", "h4", "h5"):
        return _YEAR
    classes = attrs.get("class", "").split()
    if "fomc-meeting__month" in classes:
        return _MONTH
    return _DAY if "fomc-meeting__date" in classes else None


def _last_day(year: int, month_text: str, day_text: str) -> date | None:
    """会议最后一天（声明在这一天公布）；写法认不出为 None。"""
    months = [month_number(part) for part in month_text.split("/")]
    match = _DAYS_RE.fullmatch(day_text)
    if match is None or None in months:
        return None
    crosses_month = match[2] is not None and int(match[2]) < int(match[1])
    if crosses_month != (len(months) > 1):
        return None
    try:
        return date(year, months[-1] or 0, int(match[2] or match[1]))
    except ValueError:
        return None


def parse_fomc_page(body: object) -> tuple[date, ...]:
    """会议日历页 → 每次例会的最后一天，升序去重；认不出的行跳过并记日志。

    Raises:
        ResponseFormatError: 不是网页文字，或一次会议都没解析出来（改版了）。
    """
    if not isinstance(body, str):
        raise ResponseFormatError(f"fomccalendars: 期望网页文字，实际是 {type(body).__name__}")
    days: set[date] = set()
    skipped: list[str] = []
    year: int | None = None
    month = ""
    for label, text in element_texts(body, _pick):
        if label == _YEAR:
            heading = _HEADING_RE.search(text)
            year = None if heading is None else int(heading[1])
        elif label == _MONTH:
            month = text
        elif year is not None:
            day = _last_day(year, month, text)
            if day is None:
                skipped.append(f"{year} {month} {text}")
            else:
                days.add(day)
    if skipped:
        _log.info("fomc_rows_skipped", skipped=skipped)
    if not days:
        raise ResponseFormatError("fomccalendars: 没有解析出任何会议，页面可能改版了")
    return tuple(sorted(days))


def _statement(row: object) -> tuple[date, time] | None:
    if not isinstance(row, dict) or row.get("type") != _FOMC_TYPE:
        return None
    if str(row.get("title", "")).strip().casefold() != _MEETING_TITLE:
        return None
    at = parse_clock(str(row.get("time", "")))
    month, days = _YEAR_MONTH_RE.fullmatch(str(row.get("month", ""))), str(row.get("days", ""))
    if at is None or month is None or not days.isdigit():
        return None
    try:
        return date(int(month[1]), int(month[2]), int(days)), at
    except ValueError:
        return None


def parse_statement_times(body: object) -> dict[date, time]:
    """逐日日历 JSON → 会议最后一天的声明时刻（美东当地时间）；其他条目与认不出的行不要。

    Raises:
        ResponseFormatError: 顶层结构不对。
    """
    rows = as_list(as_mapping(body, "fed calendar").get("events"), "fed calendar events")
    return dict(found for found in map(_statement, rows) if found is not None)


class FedCalendar:
    """`CalendarSource` 的实现。"""

    def __init__(
        self,
        http: HttpClient,
        clock: Clock,
        rules: CalendarRules,
        base_url: str = DEFAULT_BASE_URL,
    ) -> None:
        self._http = http
        self._clock = clock
        self._rules = rules
        self._base = base_url.rstrip("/")

    def health(self) -> SourceHealth:
        return self._http.health()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def fetch(self) -> CalendarFeed:
        """拉取议息会议日程；会议日历页失败就整体失败，JSON 失败只是没有具体时刻。"""
        days = parse_fomc_page(await self._http.get_json(f"{self._base}{_PAGE_PATH}", group=GROUP))
        times = await self._statement_times()
        self._warn_disagreement(days, times)
        entries = tuple(self._entry(day, times.get(day)) for day in days)
        _log.info("calendar_fetched", source=SOURCE, points=len(entries), last_ms=entries[-1].ts_ms,
                  with_official_time=len(times.keys() & set(days)))  # fmt: skip
        return CalendarFeed(SOURCE, frozenset({"fomc"}), entries, self._clock.now_ms())

    async def _statement_times(self) -> dict[date, time]:
        try:
            body = await self._http.get_json(f"{self._base}{_JSON_PATH}", group=GROUP)
            return parse_statement_times(body)
        except CollectorError as exc:
            _log.warning("fomc_times_unavailable", reason=str(exc),
                         default=self._rules.fomc_statement_local)  # fmt: skip
            return {}

    def _entry(self, day: date, official: time | None) -> CalendarEntry:
        """有官方时刻 = 已列进逐日日历 = 日期已确认；没有就用默认时刻并标暂定。"""
        at = self._rules.fomc_statement_time if official is None else official
        ts_ms = local_to_utc_ms(datetime.combine(day, at), self._rules.zone)
        return CalendarEntry(kind="fomc", ts_ms=ts_ms, tentative=official is None)

    def _warn_disagreement(self, days: Iterable[date], times: Mapping[date, time]) -> None:
        """两个官方文件对未来会议日期说法不一时告警；以会议日历页为准。"""
        today = local_date(self._clock.now_ms(), self._rules.zone)
        extra = sorted(day.isoformat() for day in times.keys() - set(days) if day >= today)
        if extra:
            _log.warning("fomc_dates_disagree", only_in_json=extra)


def build_fed(
    deps: MacroHttp, rules: CalendarRules, *, cycle_s: int, base_url: str = DEFAULT_BASE_URL
) -> FedCalendar:
    """按配置组装（健康源名 `fed.web`）。"""
    http = build_macro_http(deps, SOURCE, source="fed.web", cycle_s=cycle_s)
    return FedCalendar(http, deps.clock, rules, base_url)
