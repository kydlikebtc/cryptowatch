"""美国经济分析局的发布日程：GDP 与个人收入支出（PCE 物价指数随它公布）。

`GET /API/signup/release_dates.json`（官网日程页「Additional Formats」列出的格式之一）：
`{发布名: {"release_dates": [带时区的 ISO 8601, …]}, …, "file_last_updated": …}`。
免费、免密钥；没有公布限流，按天拉取。美国联邦政府作品，注明来源机构。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from common.clock import Clock
from common.logging import get_logger
from contract.macro import MacroEventKind
from market.collectors.alt.parsing import as_mapping
from market.p4.macro.calendar import CalendarEntry, CalendarFeed
from market.p4.macro.ettime import iso_to_utc_ms
from market.p4.macro.transport import GROUP, MacroHttp, build_macro_http
from netkit import HttpClient, ResponseFormatError, SourceHealth

__all__ = ["DEFAULT_BASE_URL", "SOURCE", "BeaCalendar", "build_bea", "parse_release_dates"]

_log = get_logger(__name__)

SOURCE: Final = "bea"
DEFAULT_BASE_URL: Final = "https://apps.bea.gov"
_PATH: Final = "/API/signup/release_dates.json"
_RELEASES: Final[Mapping[MacroEventKind, str]] = {
    "gdp": "Gross Domestic Product",
    "pce": "Personal Income and Outlays",
}


def _dates_of(release: object) -> tuple[int, ...]:
    """一项发布的全部时刻，升序；没带时区或格式不对的跳过（调用方记数）。"""
    dates = release.get("release_dates") if isinstance(release, dict) else None
    if not isinstance(dates, list):
        return ()
    parsed = [iso_to_utc_ms(value) for value in dates]
    skipped = parsed.count(None)
    if skipped:
        _log.warning("bea_dates_skipped", skipped=skipped, total=len(dates))
    return tuple(sorted({ts for ts in parsed if ts is not None}))


def parse_release_dates(body: object) -> dict[MacroEventKind, tuple[int, ...]]:
    """响应体 → 各类事件的发布时刻；没有可用日期的种类不返回。

    Raises:
        ResponseFormatError: 两项发布一个日期都取不到（改名或改版）。
    """
    releases = as_mapping(body, "bea release_dates")
    found = {kind: _dates_of(releases.get(name)) for kind, name in _RELEASES.items()}
    missing = [_RELEASES[kind] for kind, dates in found.items() if not dates]
    if len(missing) == len(_RELEASES):
        raise ResponseFormatError(f"bea release_dates: 没有 {missing} 的日期，可能改名了")
    if missing:
        _log.warning("bea_release_missing", missing=missing)
    return {kind: dates for kind, dates in found.items() if dates}


class BeaCalendar:
    """`CalendarSource` 的实现。"""

    def __init__(self, http: HttpClient, clock: Clock, base_url: str = DEFAULT_BASE_URL) -> None:
        self._http = http
        self._clock = clock
        self._url = f"{base_url.rstrip('/')}{_PATH}"

    def health(self) -> SourceHealth:
        return self._http.health()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def fetch(self) -> CalendarFeed:
        """拉取全部日程；失败抛 `netkit.CollectorError` 的子类。"""
        by_kind = parse_release_dates(await self._http.get_json(self._url, group=GROUP))
        entries = sorted(
            (CalendarEntry(kind=kind, ts_ms=ts) for kind, dates in by_kind.items() for ts in dates),
            key=lambda entry: entry.ts_ms,
        )
        _log.info("calendar_fetched", source=SOURCE, points=len(entries), last_ms=entries[-1].ts_ms,
                  kinds={kind: len(dates) for kind, dates in by_kind.items()})  # fmt: skip
        return CalendarFeed(SOURCE, frozenset(by_kind), tuple(entries), self._clock.now_ms())


def build_bea(deps: MacroHttp, *, cycle_s: int, base_url: str = DEFAULT_BASE_URL) -> BeaCalendar:
    """按配置组装（健康源名 `bea.rest`）。"""
    http = build_macro_http(deps, SOURCE, source="bea.rest", cycle_s=cycle_s)
    return BeaCalendar(http, deps.clock, base_url)
