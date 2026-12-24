"""两条宏观规则共用的小工具（纯函数）：同一分钟的事件并成一组、短名、日程是否可信的写法。

**同一分钟公布的几个事件算一次公布**（常见的是个人消费支出与国内生产总值同时出）：公布前后的价格
窗口完全相同，各报一条只会推送两遍、并在事后表现里把同一段行情算成两份样本。每个事件的名字都写进
文案，所以没有哪个被漏掉。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from contract.macro import MacroEvent
from market.sentinel.rules._shared import MINUTE_MS
from market.sentinel.texts import MACRO_KIND_LABELS

__all__ = ["Release", "doubt_reasons", "group_releases", "labels", "schedule_label"]

UNVERIFIED: Final = "日程未校验"
_SEP: Final = "、"


@dataclass(frozen=True, slots=True)
class Release:
    """同一分钟公布的一组事件。

    Attributes:
        ts_ms: 公布时刻，对齐到整分钟。
        high: 高重要度的事件，至少一个。
        others: 同一分钟的其余事件。
    """

    ts_ms: int
    high: tuple[MacroEvent, ...]
    others: tuple[MacroEvent, ...]


def group_releases(events: Iterable[MacroEvent]) -> tuple[Release, ...]:
    """按分钟分组，只留含高重要度事件的组，按时刻升序；组内保持日历给的顺序。"""
    groups: defaultdict[int, list[MacroEvent]] = defaultdict(list)
    for event in events:
        groups[event.ts_ms // MINUTE_MS * MINUTE_MS].append(event)
    found = (
        Release(
            ts_ms,
            tuple(event for event in group if event.importance == "high"),
            tuple(event for event in group if event.importance != "high"),
        )
        for ts_ms, group in sorted(groups.items())
    )
    return tuple(release for release in found if release.high)


def labels(events: Sequence[MacroEvent]) -> str:
    """短名，用顿号连起来；以英文结尾时补一个空格，后面好接中文。例：「CPI、PCE 」「非农」。"""
    text = _SEP.join(MACRO_KIND_LABELS[event.kind] for event in events)
    return f"{text} " if text[-1:].isascii() else text


def schedule_label(release: Release) -> str:
    """日程可信程度，放进事件明细：已校验 / 未校验 / 未校验（暂定）。"""
    if any(event.tentative for event in release.high):
        return "未校验（暂定）"
    return "已校验" if all(event.verified for event in release.high) else "未校验"


def _who(some: Sequence[MacroEvent], release: Release) -> str:
    """只有一部分事件存疑时点名是哪几个。"""
    return "" if len(some) == len(release.high) else labels(some)


def doubt_reasons(release: Release) -> str | None:
    """日程为什么不能当真；全部核对过且不是暂定的为 None。"""
    offline = [event for event in release.high if not event.verified]
    tentative = [event for event in release.high if event.tentative]
    reasons = []
    if offline:
        reasons.append(f"{_who(offline, release)}来自本地兜底表")
    if tentative:
        reasons.append(f"{_who(tentative, release)}官方仍标为暂定")
    return f"{UNVERIFIED}：{'；'.join(reasons)}" if reasons else None
