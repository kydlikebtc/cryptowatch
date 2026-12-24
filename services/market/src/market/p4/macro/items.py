"""把采集到的数据拼成 `macro` 块的条目。纯函数：时刻与数据都由调用方传入。

两级过期（规格 8.1）：数据时刻超过第一道门槛 → 保留上次的值并 `stale=true`；超过第二道 →
`available=false`、值为 null。`as_of_ms` 始终是数据自己的时刻，不会因为重新拼了一次就变新。
缺数据一律 null 或文字说明，不写 0。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Final

from common.logging import get_logger
from contract.macro import MacroItem
from market.domain import BarHtf
from market.p4.macro.bitview import OnchainDay
from market.p4.macro.calendar import CalendarView
from market.p4.macro.qqq import close_ms
from market.p4.macro.ruleset import CalendarRules, MacroV2Rules, OnchainRules, QqqRules

__all__ = [
    "CALENDAR_ID",
    "CDD_ID",
    "NASDAQ_ID",
    "PNL_ID",
    "calendar_item",
    "nasdaq_item",
    "onchain_items",
    "unconnected_items",
]

_log = get_logger(__name__)

PNL_ID: Final = "onchain_pnl"
CDD_ID: Final = "onchain_cdd"
NASDAQ_ID: Final = "nasdaq"
CALENDAR_ID: Final = "econ_calendar"

_NO_DATA: Final = "暂无数据"
_HOUR_MS: Final = 3_600_000
_DAY_MS: Final = 24 * _HOUR_MS
_MS_PER_S: Final = 1000
_USD_PER_BN: Final = 1e9
_USD_PER_YI: Final = 1e8
_COIN_DAYS_PER_M: Final = 1e6
_PCT: Final = 100.0
_VENUE_LABELS: Final = {"binance": "币安", "bybit": "Bybit"}

_Metric = Callable[[OnchainDay], float | None]
_Point = tuple[int, float]
"""(日起点毫秒, 值)。"""


def _unavailable(item_id: str, title: str, reason: str) -> MacroItem:
    _log.info("macro_item_unavailable", item=item_id, reason=reason)
    return MacroItem(
        id=item_id, title=title, available=False, reason=reason, value=None, unit=None,
        change_7d_pct=None, as_of_ms=None, source=None,
    )  # fmt: skip


# ------------------------------------------------------------------ 链上
def onchain_items(
    days: Sequence[OnchainDay], now_ms: int, rules: OnchainRules, *, error: str | None = None
) -> tuple[MacroItem, MacroItem]:
    """净实现盈亏与 CDD 两个条目，各自独立降级。

    Args:
        days: 已落库或刚拉到的逐日数据，顺序不限；还没过发布延迟的日子会被忽略。
        error: 最近一次拉取失败的原因，只在条目不可用时写进 `reason`。
    """
    final = sorted(
        (day for day in days if day.avail_ms(rules.publish_delay_h) <= now_ms),
        key=lambda day: day.day_ms,
    )
    pnl = _onchain_item(
        PNL_ID, rules.pnl_title, "usd_bn", _points(final, lambda day: day.net_usd), now_ms, rules,
        error, scale=_USD_PER_BN, total=lambda v: f"{v / _USD_PER_YI:+.1f} 亿美元",
    )  # fmt: skip
    cdd = _onchain_item(
        CDD_ID, rules.cdd_title, "coin_days_m", _points(final, lambda day: day.cdd), now_ms, rules,
        error, scale=_COIN_DAYS_PER_M, total=lambda v: f"{v / _COIN_DAYS_PER_M:.1f} 百万币天",
    )  # fmt: skip
    return pnl, cdd


def _points(days: Sequence[OnchainDay], metric: _Metric) -> list[_Point]:
    return [(day.day_ms, value) for day in days if (value := metric(day)) is not None]


def _onchain_item(
    item_id: str,
    title: str,
    unit: str,
    points: Sequence[_Point],
    now_ms: int,
    rules: OnchainRules,
    error: str | None,
    *,
    scale: float,
    total: Callable[[float], str],
) -> MacroItem:
    if not points:
        return _unavailable(item_id, title, error or _NO_DATA)
    last_day, value = points[-1]
    as_of_ms = last_day + _DAY_MS
    age_h = (now_ms - as_of_ms) / _HOUR_MS
    if age_h > rules.unavailable_after_h:
        reason = (
            f"数据停在 {_day_text(last_day)}，已超过 {rules.unavailable_after_h:g} 小时没有更新"
        )
        return _unavailable(item_id, title, reason if error is None else f"{reason}（{error}）")
    stale = age_h > rules.stale_after_h
    if stale:
        _log.warning("macro_item_stale", item=item_id, age_h=round(age_h, 1), error=error)
    return MacroItem(
        id=item_id,
        title=title,
        available=True,
        reason=None,
        value=value / scale,
        unit=unit,
        change_7d_pct=None,  # 每日流量可正可负、可接近 0，变化百分比没有意义
        as_of_ms=as_of_ms,
        source=rules.source,
        kv=(
            (f"近 {rules.sum_days} 日合计", _sum_text(points, rules.sum_days, total)),
            (f"{rules.pctile_days} 日分位", _pctile_text(points, rules)),
        ),
        note=rules.note,
        attribution=rules.attribution,
        stale=stale,
    )


def _day_text(day_ms: int) -> str:
    return datetime.fromtimestamp(day_ms / _MS_PER_S, UTC).date().isoformat()


def _window(points: Sequence[_Point], days: int) -> list[float]:
    """以最后一点为止、连续 `days` 个 UTC 日内的值；缺的日子就是少一个值。"""
    start = points[-1][0] - (days - 1) * _DAY_MS
    return [value for day_ms, value in points if day_ms >= start]


def _sum_text(points: Sequence[_Point], days: int, total: Callable[[float], str]) -> str:
    values = _window(points, days)
    return total(sum(values)) if len(values) == days else "数据不足"


def _pctile_text(points: Sequence[_Point], rules: OnchainRules) -> str:
    """最新值在窗口里的分位（并列取中间），窗口含它自己。"""
    values = _window(points, rules.pctile_days)
    if len(values) < rules.pctile_min_days:
        return f"积累中（{len(values)}/{rules.pctile_days} 天）"
    latest = values[-1]
    below = sum(value < latest for value in values)
    equal = sum(value == latest for value in values)
    return f"{(below + equal / 2) / len(values) * _PCT:.0f}%"


# ------------------------------------------------------------------ 纳指
def nasdaq_item(
    bars_1h: Sequence[BarHtf], now_ms: int, rules: QqqRules, *, error: str | None = None
) -> MacroItem:
    """纳指代理条目。只有一道门槛：最近一根 1h 条收盘超过 `max_age_h` 就不可用。

    Args:
        bars_1h: 同一场所的 1h 条，升序（`QqqFeed.bars_1h`，或从库里读出的）。
    """
    if not bars_1h:
        return _unavailable(NASDAQ_ID, rules.title, error or _NO_DATA)
    last = bars_1h[-1]
    if now_ms - close_ms(last) > rules.max_age_h * _HOUR_MS:
        reason = f"最近一根 1h K 线早于 {rules.max_age_h:g} 小时"
        return _unavailable(
            NASDAQ_ID, rules.title, reason if error is None else f"{reason}（{error}）"
        )
    label = _VENUE_LABELS.get(last.venue, last.venue)
    return MacroItem(
        id=NASDAQ_ID,
        title=rules.title,
        available=True,
        reason=None,
        value=last.close,
        unit="usd",
        change_7d_pct=_change_pct(bars_1h, rules.change_days),
        as_of_ms=close_ms(last),
        source=label,
        note=rules.note.replace("{venue}", label),
    )


def _change_pct(bars: Sequence[BarHtf], days: int) -> float | None:
    """相对 `days` 天前同一小时那根条的变化；那根条缺失为 None，不拿相邻的冒充。"""
    target = bars[-1].open_ms - days * _DAY_MS
    reference = next((bar for bar in bars if bar.open_ms == target), None)
    return None if reference is None else (bars[-1].close / reference.close - 1) * _PCT


# ------------------------------------------------------------------ 日历
def calendar_item(
    view: CalendarView, now_ms: int, rules: CalendarRules, *, error: str | None = None
) -> MacroItem:
    """经济日历条目：`value` = 距下一事件的小时数；倒计时由前端用 `events[0].ts_ms` 实时算。

    日历没有「过期」一说：在线日程太旧时 `build_calendar` 已经改用兜底表，这里把哪些种类
    「日程未校验」、哪些只按内置的年度日程、哪些「缺少日程」写进小字。
    """
    if not view.events:
        reason = f"未来 {rules.horizon_days} 天内没有已知日程"
        return _unavailable(
            CALENDAR_ID, rules.title, reason if error is None else f"{reason}（{error}）"
        )
    following = view.events[0]
    agencies = "、".join(dict.fromkeys(event.source for event in view.events))
    return MacroItem(
        id=CALENDAR_ID,
        title=rules.title,
        available=True,
        reason=None,
        value=round((following.ts_ms - now_ms) / _HOUR_MS, 1),
        unit="h",
        change_7d_pct=None,
        as_of_ms=following.verified_ms,
        source=following.source,
        kv=(("事件", following.title),),
        note=_calendar_note(view, rules),
        attribution=rules.attribution.replace("{agencies}", agencies),
    )


def _calendar_note(view: CalendarView, rules: CalendarRules) -> str | None:
    def labels(kinds: Sequence[str]) -> str:
        return "、".join(rule.label for rule in rules.kinds if rule.kind in kinds)

    parts: list[str] = []
    if view.unverified:
        everything = {event.kind for event in view.events} == set(view.unverified)
        parts.append("日程未校验" if everything else f"日程未校验：{labels(view.unverified)}")
    if view.table_only:
        checked = min(  # 各机构的表不是同一天对照的，报最早的那天
            event.verified_ms
            for event in view.events
            if event.kind in view.table_only and event.verified_ms is not None
        )
        parts.append(
            f"按内置年度日程（{_day_text(checked)} 起对照过官方原文）：{labels(view.table_only)}"
        )
    if view.missing:
        parts.append(f"缺少日程：{labels(view.missing)}")
    return "；".join(parts) or None


# ------------------------------------------------------------------ 不接的条目
def unconnected_items(rules: MacroV2Rules) -> tuple[MacroItem, ...]:
    """因许可原因不接的条目：保留在列表里并写明原因。"""
    return tuple(
        MacroItem(
            id=item.id, title=item.title, available=False, reason=item.reason, value=None,
            unit=None, change_7d_pct=None, as_of_ms=None, source=None,
        )
        for item in rules.unconnected
    )  # fmt: skip
