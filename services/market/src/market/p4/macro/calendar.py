"""经济日历：把各官方日程与兜底表合成一份未来事件列表。只有日程，没有预期值与实际值。

规则（规格 8.1）：
- 按事件种类取数：在线日程够新、且列了未来的日期，就用在线的，`verified=true`；
- 否则用兜底表，`verified=false`（契约里这个字段只指「本轮在线核对过」）。表里的行带着自己对照官方
  原文的时刻：有这个时刻的归入 `table_only`，从未对照过的才归入 `unverified`、注明「日程未校验」；
- 在线结果与兜底表不一致时打一条告警级日志，以在线结果为准（`compare_with_fallback`）。

本模块是纯函数：时刻由调用方传入，不发请求。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Protocol

from common.logging import get_logger
from contract.macro import MacroEvent, MacroEventKind
from market.p4.macro.ettime import local_date
from market.p4.macro.ruleset import CalendarRules, FallbackRow
from netkit import SourceHealth

__all__ = [
    "CalendarEntry",
    "CalendarFeed",
    "CalendarMismatch",
    "CalendarSource",
    "CalendarView",
    "build_calendar",
    "compare_with_fallback",
    "fallback_entries",
]

_log = get_logger(__name__)

_HOUR_MS: Final = 3_600_000
_DAY_MS: Final = 24 * _HOUR_MS
_MS_PER_S: Final = 1000


@dataclass(frozen=True, slots=True)
class CalendarEntry:
    """一个日程。

    Attributes:
        ts_ms: 公布 / 声明时刻。
        tentative: 官方尚未确认的暂定日期。
        title: 兜底表自带的标题；在线条目为 None，用规则里的标题。
        verified_ms: 兜底表条目的核对时刻；在线条目为 None，用所在 `CalendarFeed` 的取数时刻。
    """

    kind: MacroEventKind
    ts_ms: int
    tentative: bool = False
    title: str | None = None
    verified_ms: int | None = None


@dataclass(frozen=True, slots=True)
class CalendarFeed:
    """一个官方来源一次成功拉取的结果。

    Attributes:
        source: 来源名（"bea"、"fed"、"bls"）。
        kinds: 这次确实读到的事件种类；读不到的种类不在里面，由兜底表补。
        entries: 全部日程（含已过去的），升序。
    """

    source: str
    kinds: frozenset[MacroEventKind]
    entries: tuple[CalendarEntry, ...]
    fetched_ms: int


class CalendarSource(Protocol):
    """一个官方日程来源。失败抛 `netkit.CollectorError` 的子类，不返回半截数据。"""

    async def fetch(self) -> CalendarFeed: ...

    def health(self) -> SourceHealth: ...

    async def aclose(self) -> None: ...


@dataclass(frozen=True, slots=True)
class CalendarView:
    """合并后的日历。

    Attributes:
        events: 展示窗口内的事件，按时刻升序，条数有上限。
        next_high_ms: 下一个高重要度事件的时刻，不受展示窗口限制（`cal.next_high_ms` 序列用）；
            一个都不知道为 None。
        unverified: `events` 里含「从未对照过官方原文」的日程的种类。
        table_only: `events` 里只按兜底表给出、但表里的行都对照过官方原文的种类。
        missing: 在线与兜底表都没有任何未来日程的种类。
    """

    events: tuple[MacroEvent, ...]
    next_high_ms: int | None
    unverified: tuple[MacroEventKind, ...]
    table_only: tuple[MacroEventKind, ...]
    missing: tuple[MacroEventKind, ...]


@dataclass(frozen=True, slots=True)
class CalendarMismatch:
    """某一类事件在线日程与兜底表的差异；时刻是当地时间文本，便于人工核对。"""

    kind: MacroEventKind
    only_online: tuple[str, ...]
    only_fallback: tuple[str, ...]


def fallback_entries(rows: Iterable[FallbackRow]) -> tuple[CalendarEntry, ...]:
    """兜底表 → 日历条目（当地时间换算成 UTC 毫秒），按时刻升序。"""
    entries = (
        CalendarEntry(
            kind=row.kind,
            ts_ms=row.ts_ms,
            tentative=row.tentative,
            title=row.title,
            verified_ms=None
            if row.verified_at is None
            else int(row.verified_at.timestamp()) * _MS_PER_S,
        )
        for row in rows
    )
    return tuple(sorted(entries, key=lambda entry: entry.ts_ms))


def _future(
    entries: Iterable[CalendarEntry], kind: MacroEventKind, now_ms: int
) -> tuple[CalendarEntry, ...]:
    kept = [entry for entry in entries if entry.kind == kind and entry.ts_ms > now_ms]
    return tuple(sorted(kept, key=lambda entry: entry.ts_ms))


def _to_event(entry: CalendarEntry, rules: CalendarRules, online_ms: int | None) -> MacroEvent:
    """`online_ms` 不为 None 表示来自在线日程，值为取数时刻。"""
    rule = rules.rule_for(entry.kind)
    return MacroEvent(
        id=f"{entry.kind}-{local_date(entry.ts_ms, rules.zone).isoformat()}",
        kind=entry.kind,
        title=entry.title or rule.title,
        ts_ms=entry.ts_ms,
        importance=rule.importance,
        tentative=entry.tentative,
        verified=online_ms is not None,
        verified_ms=entry.verified_ms if online_ms is None else online_ms,
        source=rule.agency,
    )


def _pick_online(
    feeds: Sequence[CalendarFeed], kind: MacroEventKind, now_ms: int, max_age_ms: float
) -> tuple[tuple[CalendarEntry, ...], int] | None:
    """最新一份够新、且列了该类未来日程的在线结果；没有为 None。"""
    for feed in sorted(feeds, key=lambda item: item.fetched_ms, reverse=True):
        if kind not in feed.kinds or now_ms - feed.fetched_ms > max_age_ms:
            continue
        entries = _future(feed.entries, kind, now_ms)
        if entries:
            return entries, feed.fetched_ms
    return None


def _events_of(
    kind: MacroEventKind,
    feeds: Sequence[CalendarFeed],
    fallback: Sequence[CalendarEntry],
    now_ms: int,
    rules: CalendarRules,
) -> tuple[MacroEvent, ...]:
    online = _pick_online(feeds, kind, now_ms, rules.verified_max_age_h * _HOUR_MS)
    entries, online_ms = online or (_future(fallback, kind, now_ms), None)
    by_id: Mapping[str, MacroEvent] = {
        event.id: event
        for event in (_to_event(entry, rules, online_ms) for entry in reversed(entries))
    }  # 同一天的同类事件只留最早的一个（倒着放，早的覆盖晚的）
    return tuple(by_id.values())


def build_calendar(
    feeds: Sequence[CalendarFeed],
    fallback: Sequence[CalendarEntry],
    now_ms: int,
    rules: CalendarRules,
) -> CalendarView:
    """合成未来事件列表。

    Args:
        feeds: 各来源最近一次成功的结果；某个来源没成功过就不放。
        fallback: `fallback_entries` 换算好的兜底表。
        now_ms: 当前时刻；只收严格晚于它的事件。
    """
    order = {rule.kind: index for index, rule in enumerate(rules.kinds)}
    per_kind = {kind: _events_of(kind, feeds, fallback, now_ms, rules) for kind in order}
    upcoming = sorted(
        (event for events in per_kind.values() for event in events),
        key=lambda event: (event.ts_ms, order[event.kind]),
    )
    end_ms = now_ms + rules.horizon_days * _DAY_MS
    shown = tuple(event for event in upcoming if event.ts_ms <= end_ms)[: rules.max_events]
    unverified = {event.kind for event in shown if event.verified_ms is None}
    offline = {event.kind for event in shown if not event.verified}
    view = CalendarView(
        events=shown,
        next_high_ms=next((e.ts_ms for e in upcoming if e.importance == "high"), None),
        unverified=tuple(kind for kind in order if kind in unverified),
        table_only=tuple(kind for kind in order if kind in offline - unverified),
        missing=tuple(kind for kind, events in per_kind.items() if not events),
    )
    _log.info(
        "calendar_built",
        events=len(shown),
        next_event=shown[0].id if shown else None,
        next_high_ms=view.next_high_ms,
        unverified=list(view.unverified),
        table_only=list(view.table_only),
        missing=list(view.missing),
        feeds={feed.source: now_ms - feed.fetched_ms for feed in feeds},
    )
    return view


def _local_text(ts_ms: int, rules: CalendarRules) -> str:
    moment = datetime.fromtimestamp(ts_ms / _MS_PER_S, rules.zone)
    return moment.replace(tzinfo=None).isoformat(timespec="minutes")


def compare_with_fallback(
    feed: CalendarFeed,
    fallback: Sequence[CalendarEntry],
    now_ms: int,
    rules: CalendarRules,
) -> tuple[CalendarMismatch, ...]:
    """在线日程与兜底表对账：只比未来的日程，逐类返回差异并各打一条告警级日志。

    在线条目里晚于兜底表最后一条的不算差异（只是表还没更新到那么远）；兜底表里该类已经没有
    未来条目时，在线的全部条目都列出来，提醒该更新表了。
    """
    found: list[CalendarMismatch] = []
    for kind in (rule.kind for rule in rules.kinds if rule.kind in feed.kinds):
        online = {entry.ts_ms for entry in _future(feed.entries, kind, now_ms)}
        table = {entry.ts_ms for entry in _future(fallback, kind, now_ms)}
        if not online:
            continue
        horizon = max(table, default=max(online))
        only_online = sorted(ts for ts in online - table if ts <= horizon)
        only_fallback = sorted(table - online)
        if only_online or only_fallback:
            found.append(
                CalendarMismatch(
                    kind=kind,
                    only_online=tuple(_local_text(ts, rules) for ts in only_online),
                    only_fallback=tuple(_local_text(ts, rules) for ts in only_fallback),
                )
            )
    for item in found:
        _log.warning(
            "calendar_fallback_mismatch",
            source=feed.source,
            kind=item.kind,
            only_online=list(item.only_online),
            only_fallback=list(item.only_fallback),
        )
    return tuple(found)
