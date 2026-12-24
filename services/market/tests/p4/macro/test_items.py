"""条目拼装：单位、合计与分位、两级过期降级、署名与口径小字。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from contract.macro import MacroItem
from market.domain import BarHtf
from market.p4.macro.bitview import OnchainDay, parse_bulk
from market.p4.macro.calendar import CalendarEntry, CalendarFeed, CalendarView, build_calendar
from market.p4.macro.items import (
    calendar_item,
    nasdaq_item,
    onchain_items,
    unconnected_items,
)
from market.p4.macro.qqq import close_ms
from market.p4.macro.ruleset import MacroV2Rules

HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS


def _utc(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp() * 1000)


@pytest.fixture
def days(load_json: Any) -> tuple[OnchainDay, ...]:
    return parse_bulk(load_json("bitview", "bulk_day1_100d.json"), _utc("2026-09-14"))


# ------------------------------------------------------------------ 链上
def test_onchain_values(days: Sequence[OnchainDay], now_ms: int, rules: MacroV2Rules) -> None:
    pnl, cdd = onchain_items(days, now_ms, rules.onchain)
    assert (pnl.id, pnl.unit, pnl.available, pnl.stale) == ("onchain_pnl", "usd_bn", True, False)
    assert pnl.value == pytest.approx(0.10713612024)
    assert pnl.as_of_ms == _utc("2026-12-23")  # 12 月 22 日这一天的结束时刻
    assert pnl.change_7d_pct is None
    assert pnl.attribution == "链上数据：Bitview (bitview.space)，CC BY 4.0"
    assert "完整 UTC 日" in (pnl.note or "")
    # 12-16 至 12-22 七天之和：−202.83 亿美元（录制数据手工加总）。
    week = sum(d.net_usd or 0 for d in days[-7:])
    assert dict(pnl.kv)["近 7 日合计"] == f"{week / 1e8:+.1f} 亿美元" == "-202.8 亿美元"
    assert (cdd.id, cdd.unit) == ("onchain_cdd", "coin_days_m")
    assert cdd.value == pytest.approx(43.61958930921936)
    assert dict(cdd.kv)["近 7 日合计"] == "378.5 百万币天"
    window = [d.cdd or 0 for d in days[-90:]]
    below = sum(v < window[-1] for v in window)
    assert dict(cdd.kv)["90 日分位"] == f"{(below + 0.5) / 90 * 100:.0f}%"


def test_onchain_two_level_degradation(days: Sequence[OnchainDay], rules: MacroV2Rules) -> None:
    end = days[-1].end_ms
    for age_h, stale in ((36, False), (36.01, True), (72, True)):
        for item in onchain_items(days, end + int(age_h * HOUR_MS), rules.onchain):
            assert (item.available, item.stale) == (True, stale), age_h
            assert item.as_of_ms == end  # 时刻如实保留，不装成新的
    for item in onchain_items(days, end + int(72.01 * HOUR_MS), rules.onchain, error="HTTP 503"):
        assert (item.available, item.value, item.stale) == (False, None, False)
        assert "2026-12-22" in (item.reason or "")
        assert "HTTP 503" in (item.reason or "")
        assert item.kv == ()


def test_onchain_without_data(now_ms: int, rules: MacroV2Rules) -> None:
    pnl, cdd = onchain_items((), now_ms, rules.onchain, error="拉取失败：HTTP 503")
    assert (pnl.available, pnl.reason) == (False, "拉取失败：HTTP 503")
    assert cdd.reason == "拉取失败：HTTP 503"
    assert onchain_items((), now_ms, rules.onchain)[0].reason == "暂无数据"


def test_onchain_metrics_degrade_independently(
    days: Sequence[OnchainDay], now_ms: int, rules: MacroV2Rules
) -> None:
    holes = [*days[:-1], replace(days[-1], net_usd=None)]
    pnl, cdd = onchain_items(holes, now_ms, rules.onchain)
    assert pnl.as_of_ms == days[-2].end_ms  # 退回最近一个有值的日子，不写 0
    assert pnl.value == pytest.approx(-2.53798593384)
    assert cdd.as_of_ms == days[-1].end_ms


def test_onchain_ignores_days_not_final_yet(
    days: Sequence[OnchainDay], rules: MacroV2Rules
) -> None:
    early = days[-1].end_ms + 3 * HOUR_MS - 1
    assert onchain_items(days, early, rules.onchain)[0].as_of_ms == days[-2].end_ms
    assert onchain_items(days, early + 1, rules.onchain)[0].as_of_ms == days[-1].end_ms


def test_onchain_gaps_are_not_summed_as_zero(
    days: Sequence[OnchainDay], now_ms: int, rules: MacroV2Rules
) -> None:
    gap = [*days[:-3], *days[-2:]]
    assert dict(onchain_items(gap, now_ms, rules.onchain)[0].kv)["近 7 日合计"] == "数据不足"
    few = onchain_items(days[-9:], now_ms, rules.onchain)[1]
    assert dict(few.kv)["90 日分位"] == "积累中（9/90 天）"
    enough = onchain_items(days[-45:], now_ms, rules.onchain)[1]
    assert dict(enough.kv)["90 日分位"].endswith("%")


def test_onchain_order_does_not_matter(
    days: Sequence[OnchainDay], now_ms: int, rules: MacroV2Rules
) -> None:
    expected = onchain_items(days, now_ms, rules.onchain)
    assert onchain_items(days[::-1], now_ms, rules.onchain) == expected


# ------------------------------------------------------------------ 纳指
def _hourly(last_close_ms: int, prices: Sequence[float], venue: Any = "binance") -> list[BarHtf]:
    n = len(prices)
    return [
        BarHtf(venue, "perp", "QQQ", "1h", last_close_ms - HOUR_MS * (n - i), p, p, p, p, 1.0)
        for i, p in enumerate(prices)
    ]


def test_nasdaq(now_ms: int, rules: MacroV2Rules) -> None:
    last = now_ms - now_ms % HOUR_MS
    bars = _hourly(last, [600.0, *([610.0] * 167), 612.0])
    assert close_ms(bars[-1]) == last
    item = nasdaq_item(bars, now_ms, rules.qqq)
    assert (item.id, item.value, item.unit, item.source) == ("nasdaq", 612.0, "usd", "币安")
    assert item.change_7d_pct == pytest.approx(2.0)
    assert item.as_of_ms == last
    assert item.note == ("币安 QQQUSDT 永续，非纳斯达克官方行情；周末与休市时段的读数来自永续盘口")


def test_nasdaq_names_the_venue_it_really_used(now_ms: int, rules: MacroV2Rules) -> None:
    item = nasdaq_item(_hourly(now_ms, [600.0], "bybit"), now_ms, rules.qqq)
    assert item.source == "Bybit"
    assert (item.note or "").startswith("Bybit QQQUSDT 永续")
    assert item.change_7d_pct is None  # 历史不够 7 天


def test_nasdaq_change_needs_the_exact_reference_bar(now_ms: int, rules: MacroV2Rules) -> None:
    bars = _hourly(now_ms, [600.0, 601.0, *([610.0] * 166), 612.0])
    assert nasdaq_item(bars, now_ms, rules.qqq).change_7d_pct is not None
    assert nasdaq_item([bars[0], *bars[2:]], now_ms, rules.qqq).change_7d_pct is not None
    without = [bars[0], bars[1], *bars[3:]]
    assert nasdaq_item(without[2:], now_ms, rules.qqq).change_7d_pct is None


def test_nasdaq_goes_unavailable_after_two_hours(now_ms: int, rules: MacroV2Rules) -> None:
    fresh = nasdaq_item(_hourly(now_ms - 2 * HOUR_MS, [600.0]), now_ms, rules.qqq)
    assert (fresh.available, fresh.stale) == (True, False)
    old = nasdaq_item(_hourly(now_ms - 2 * HOUR_MS - 1, [600.0]), now_ms, rules.qqq)
    assert (old.available, old.value) == (False, None)
    assert "2 小时" in (old.reason or "")
    assert nasdaq_item([], now_ms, rules.qqq, error="两路都连不上").reason == "两路都连不上"


# ------------------------------------------------------------------ 日历
def _view(
    rules: MacroV2Rules, now_ms: int, online: Sequence[CalendarEntry],
    fallback: Sequence[CalendarEntry] = (),
) -> CalendarView:  # fmt: skip
    kinds = frozenset(e.kind for e in online)
    feeds = [CalendarFeed("bea", kinds, tuple(online), now_ms - HOUR_MS)] if online else []
    return build_calendar(feeds, fallback, now_ms, rules.calendar)


def test_calendar_item_verified(now_ms: int, rules: MacroV2Rules) -> None:
    online = [CalendarEntry("pce", now_ms + 5 * HOUR_MS), CalendarEntry("cpi", now_ms + DAY_MS)]
    item = calendar_item(_view(rules, now_ms, online), now_ms, rules.calendar)
    assert (item.id, item.available, item.value, item.unit) == ("econ_calendar", True, 5.0, "h")
    assert item.as_of_ms == now_ms - HOUR_MS
    assert item.source == "美国经济分析局"
    assert item.attribution == "日程来源：美国经济分析局、美国劳工统计局"
    assert dict(item.kv) == {"事件": "个人消费支出价格指数"}
    assert item.note == "缺少日程：议息会议、非农、PPI、GDP"


def test_calendar_item_says_what_comes_from_the_yearly_table(
    now_ms: int, rules: MacroV2Rules, fallback: Sequence[CalendarEntry]
) -> None:
    online = [CalendarEntry("pce", now_ms + 5 * HOUR_MS)]
    mixed = calendar_item(_view(rules, now_ms, online, fallback), now_ms, rules.calendar)
    assert (
        mixed.note == "按内置年度日程（2026-12-23 起对照过官方原文）：议息会议、CPI、非农、PPI、GDP"
    )
    alone = calendar_item(_view(rules, now_ms, (), fallback), now_ms, rules.calendar)
    assert "议息会议、CPI、非农、PCE、PPI、GDP" in (alone.note or "")
    assert "未校验" not in (mixed.note or "") + (alone.note or "")
    assert alone.available is True


def test_calendar_item_names_only_the_kinds_nobody_ever_checked(
    now_ms: int, rules: MacroV2Rules
) -> None:
    table = [
        CalendarEntry("cpi", now_ms + HOUR_MS, verified_ms=_utc("2026-12-24T18:30:50")),
        CalendarEntry("nfp", now_ms + 2 * HOUR_MS),
    ]
    item = calendar_item(_view(rules, now_ms, (), table), now_ms, rules.calendar)
    assert item.note == (
        "日程未校验：非农；按内置年度日程（2026-12-24 起对照过官方原文）：CPI；"
        "缺少日程：议息会议、PCE、PPI、GDP"
    )
    never = calendar_item(_view(rules, now_ms, (), table[1:]), now_ms, rules.calendar)
    assert (never.note or "").startswith("日程未校验；缺少日程：")


def test_calendar_item_unavailable(now_ms: int, rules: MacroV2Rules) -> None:
    empty = _view(rules, now_ms, ())
    item = calendar_item(empty, now_ms, rules.calendar)
    assert (item.available, item.reason) == (False, "未来 45 天内没有已知日程")
    failed = calendar_item(empty, now_ms, rules.calendar, error="HTTP 503")
    assert failed.reason == "未来 45 天内没有已知日程（HTTP 503）"


def test_unconnected_items(rules: MacroV2Rules) -> None:
    items = unconnected_items(rules)
    assert [i.id for i in items] == ["etf_flow", "kalshi_fed"]
    assert all(isinstance(i, MacroItem) and not i.available for i in items)
