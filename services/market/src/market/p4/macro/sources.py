"""按配置装配宏观来源；每个来源独立的客户端、健康项与周期，任何一个失败只影响自己。

这里只负责「建出来」和「把日历几路隔离着拉一遍」，什么时候拉、结果怎么落库归接线模块。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final, Self

from common.logging import get_logger
from market.config import Settings
from market.p4.macro.bitview import BitviewCollector, build_bitview
from market.p4.macro.cal_bea import build_bea
from market.p4.macro.cal_bls import build_bls
from market.p4.macro.cal_fed import build_fed
from market.p4.macro.calendar import (
    CalendarEntry,
    CalendarFeed,
    CalendarSource,
    compare_with_fallback,
)
from market.p4.macro.qqq import QqqCollector, build_qqq
from market.p4.macro.ruleset import CalendarRules, MacroV2Rules
from market.p4.macro.transport import MacroHttp
from market.ports import KlinesHtfSource
from netkit import CollectorError, SourceHealth

__all__ = [
    "DEFAULT_SOURCES",
    "KNOWN_SOURCES",
    "CalendarFetch",
    "MacroOptions",
    "MacroSources",
    "build_macro_sources",
]

_log = get_logger(__name__)

DEFAULT_SOURCES: Final = ("qqq", "bitview", "bea", "fed")
KNOWN_SOURCES: Final = (*DEFAULT_SOURCES, "bls")


@dataclass(frozen=True, slots=True)
class MacroOptions:
    """宏观来源的运行配置（规格第 14 节），一般用 `from_settings` 从环境配置得到。

    Attributes:
        sources: `MARKET_MACRO_SOURCES`。
        http_contact: `MARKET_HTTP_CONTACT`；空白等于没配。不出现在 repr 与日志里。
        interval_s: `MARKET_MACRO_INTERVAL_S`，纳指与链上的周期。
        calendar_interval_s: `MARKET_CALENDAR_INTERVAL_S`，各日程源的周期。
    """

    sources: tuple[str, ...] = DEFAULT_SOURCES
    http_contact: str | None = field(default=None, repr=False)
    interval_s: int = 3600
    calendar_interval_s: int = 86_400

    def __post_init__(self) -> None:
        unknown = sorted(set(self.sources) - set(KNOWN_SOURCES))
        if unknown:
            raise ValueError(f"未知的宏观来源 {unknown}（可用: {list(KNOWN_SOURCES)}）")
        if len(self.sources) != len(set(self.sources)):
            raise ValueError(f"宏观来源重复: {list(self.sources)}")
        for name in ("interval_s", "calendar_interval_s"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} 必须为正数: {getattr(self, name)}")

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        """从环境配置取出宏观来源用到的几项。"""
        contact = settings.http_contact
        return cls(
            sources=settings.macro_sources,
            http_contact=None if contact is None else contact.get_secret_value(),
            interval_s=settings.macro_interval_s,
            calendar_interval_s=settings.calendar_interval_s,
        )

    @property
    def contact(self) -> str | None:
        """去掉首尾空白后的联系方式；没配为 None。"""
        value = (self.http_contact or "").strip()
        return value or None


@dataclass(frozen=True, slots=True)
class CalendarFetch:
    """一轮日历拉取：成功的结果与各来源的失败原因。"""

    feeds: tuple[CalendarFeed, ...]
    errors: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class MacroSources:
    """已启用的来源；没启用的为 None 或不在 `calendars` 里。"""

    rules: MacroV2Rules
    qqq: QqqCollector | None
    bitview: BitviewCollector | None
    calendars: Mapping[str, CalendarSource]

    def _all(self) -> tuple[QqqCollector | BitviewCollector | CalendarSource, ...]:
        singles = (item for item in (self.qqq, self.bitview) if item is not None)
        return (*singles, *self.calendars.values())

    def health(self) -> tuple[SourceHealth, ...]:
        """每个来源一项健康状态。"""
        return tuple(source.health() for source in self._all())

    async def aclose(self) -> None:
        """释放连接，可重复调用。"""
        for source in self._all():
            await source.aclose()

    async def fetch_calendars(
        self, fallback: Sequence[CalendarEntry], rules: CalendarRules
    ) -> CalendarFetch:
        """逐个拉取日程源并与兜底表对账；失败的只记在 `errors` 里，不抛出。

        调用方要保留各来源**上一次**成功的 `CalendarFeed`，和这次成功的合在一起传给
        `build_calendar`——它按取数时刻挑最新的，并在太旧时改用兜底表。
        """
        feeds: list[CalendarFeed] = []
        errors: dict[str, str] = {}
        for name, source in self.calendars.items():
            try:
                feed = await source.fetch()
            except CollectorError as exc:
                errors[name] = str(exc)
                _log.warning("calendar_source_failed", source=name, reason=str(exc),
                             status=getattr(exc, "status", None))  # fmt: skip
                continue
            except Exception as exc:  # 解析器的意外错误也不许拖垮别的来源
                errors[name] = f"内部错误: {type(exc).__name__}"
                _log.exception("calendar_source_crashed", source=name)
                continue
            feeds.append(feed)
            compare_with_fallback(feed, fallback, feed.fetched_ms, rules)
        return CalendarFetch(tuple(feeds), MappingProxyType(errors))


def _build_calendars(
    deps: MacroHttp, options: MacroOptions, rules: CalendarRules
) -> dict[str, CalendarSource]:
    cycle_s = options.calendar_interval_s
    calendars: dict[str, CalendarSource] = {}
    if "bea" in options.sources:
        calendars["bea"] = build_bea(deps, cycle_s=cycle_s)
    if "fed" in options.sources:
        calendars["fed"] = build_fed(deps, rules, cycle_s=cycle_s)
    if "bls" in options.sources:
        if options.contact is None:
            _log.warning("macro_source_skipped", source="bls",
                         reason="没有配置 MARKET_HTTP_CONTACT，不向该官方源发请求")  # fmt: skip
        else:
            calendars["bls"] = build_bls(deps, rules, contact=options.contact, cycle_s=cycle_s)
    return calendars


def build_macro_sources(
    deps: MacroHttp, options: MacroOptions, rules: MacroV2Rules, primary: KlinesHtfSource
) -> MacroSources:
    """装配全部启用的来源。

    Args:
        primary: 运行时现有的币安采集器（取 QQQUSDT 永续 K 线用），本模块不负责关闭它。

    Raises:
        ValueError: 启用了 `bls` 且配置了联系方式，但联系方式是占位值或不像邮箱 / 网址。
    """
    enabled = options.sources
    sources = MacroSources(
        rules=rules,
        qqq=build_qqq(deps, rules.qqq, primary, cycle_s=options.interval_s)
        if "qqq" in enabled
        else None,
        bitview=build_bitview(deps, rules.onchain, cycle_s=options.interval_s)
        if "bitview" in enabled
        else None,
        calendars=MappingProxyType(_build_calendars(deps, options, rules.calendar)),
    )
    _log.info(
        "macro_sources_built",
        rule_version=rules.rule_version,
        requested=list(enabled),
        calendars=list(sources.calendars),
        qqq=sources.qqq is not None,
        bitview=sources.bitview is not None,
    )
    return sources
