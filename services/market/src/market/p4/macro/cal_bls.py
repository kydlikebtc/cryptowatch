"""美国劳工统计局的逐项日程页：CPI、非农、PPI。

`GET /schedule/news_release/{cpi,empsit,ppi}.htm`，每页一张表：
参考月份、公布日期、公布时刻（美东）。
官方条款保留拦截「不含所有者联系方式的自动程序」的权利，不带联系方式的请求实测返回 403。
所以本来源**没有联系方式就构造不出来**，也就不会发出任何请求；那时 CPI、非农只用
兜底表并标「未校验」。

带联系方式之后是否放行、页面表格的确切结构都还没有核实（见 README.md 的未核实项）；解析因此不依赖
列的位置，只要求一行里既有完整日期又有时刻。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Final
from zoneinfo import ZoneInfo

from common.clock import Clock
from common.logging import get_logger
from contract.macro import MacroEventKind
from market.p4.macro.calendar import CalendarEntry, CalendarFeed
from market.p4.macro.ettime import local_to_utc_ms, parse_clock, parse_us_date
from market.p4.macro.htmltext import table_rows
from market.p4.macro.ruleset import CalendarRules
from market.p4.macro.transport import (
    GROUP,
    MacroHttp,
    NotConnectedError,
    build_macro_http,
    contact_user_agent,
)
from netkit import CollectorError, HttpClient, ResponseFormatError, SourceHealth

__all__ = ["DEFAULT_BASE_URL", "SOURCE", "BlsCalendar", "build_bls", "parse_schedule"]

_log = get_logger(__name__)

SOURCE: Final = "bls"
DEFAULT_BASE_URL: Final = "https://www.bls.gov"
_PATH: Final = "/schedule/news_release/{page}.htm"
_PAGES: Final[Mapping[MacroEventKind, str]] = {"cpi": "cpi", "nfp": "empsit", "ppi": "ppi"}


def _release_ms(row: tuple[str, ...], tz: ZoneInfo) -> int | None:
    day = next((found for cell in row if (found := parse_us_date(cell)) is not None), None)
    at = next((clock for cell in row if (clock := parse_clock(cell)) is not None), None)
    if day is None or at is None:
        return None
    return local_to_utc_ms(datetime.combine(day, at), tz)


def parse_schedule(body: object, tz: ZoneInfo) -> tuple[int, ...]:
    """一个日程页 → 公布时刻，升序去重；缺日期或缺时刻的行跳过，不猜时刻。

    Raises:
        ResponseFormatError: 不是网页文字，或一行都没解析出来（改版了）。
    """
    if not isinstance(body, str):
        raise ResponseFormatError(f"bls schedule: 期望网页文字，实际是 {type(body).__name__}")
    rows = table_rows(body)
    found = {ts for row in rows if (ts := _release_ms(row, tz)) is not None}
    if not found:
        raise ResponseFormatError(f"bls schedule: {len(rows)} 行里没有日期与时刻都齐的，可能改版了")
    return tuple(sorted(found))


class BlsCalendar:
    """`CalendarSource` 的实现；三个页面彼此隔离，全部失败才算失败。"""

    def __init__(
        self,
        http: HttpClient,
        clock: Clock,
        rules: CalendarRules,
        base_url: str = DEFAULT_BASE_URL,
    ) -> None:
        self._http = http
        self._clock = clock
        self._zone = rules.zone
        self._base = base_url.rstrip("/")

    def health(self) -> SourceHealth:
        return self._http.health()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def fetch(self) -> CalendarFeed:
        """逐页拉取；失败的那一类不进结果。

        三页全失败时抛最后一个错误，但只要有一页对方回应过就抛那一页的：额度已经用掉，不能报成
        「没连上」，否则闸门会很快再试（这个站点每天只给约 25 次）。
        """
        by_kind: dict[MacroEventKind, tuple[int, ...]] = {}
        last_error: CollectorError | None = None
        for kind, page in _PAGES.items():
            url = f"{self._base}{_PATH.format(page=page)}"
            try:
                by_kind[kind] = parse_schedule(
                    await self._http.get_json(url, group=GROUP), self._zone
                )
            except CollectorError as exc:
                if last_error is None or not isinstance(exc, NotConnectedError):
                    last_error = exc
                _log.warning("bls_page_failed", kind=kind, reason=str(exc))
        if not by_kind and last_error is not None:
            raise last_error
        entries = sorted(
            (CalendarEntry(kind=kind, ts_ms=ts) for kind, dates in by_kind.items() for ts in dates),
            key=lambda entry: entry.ts_ms,
        )
        _log.info("calendar_fetched", source=SOURCE, points=len(entries), last_ms=entries[-1].ts_ms,
                  kinds={kind: len(dates) for kind, dates in by_kind.items()})  # fmt: skip
        return CalendarFeed(SOURCE, frozenset(by_kind), tuple(entries), self._clock.now_ms())


def build_bls(
    deps: MacroHttp,
    rules: CalendarRules,
    *,
    contact: str,
    cycle_s: int,
    base_url: str = DEFAULT_BASE_URL,
) -> BlsCalendar:
    """按配置组装（健康源名 `bls.web`），User-Agent 带上运维联系方式。

    Raises:
        ValueError: 联系方式为空、是占位值或不像邮箱 / 网址。
    """
    http = build_macro_http(
        deps,
        SOURCE,
        source="bls.web",
        cycle_s=cycle_s,
        user_agent=contact_user_agent(deps.settings.http_user_agent, contact),
    )
    return BlsCalendar(http, deps.clock, rules, base_url)
