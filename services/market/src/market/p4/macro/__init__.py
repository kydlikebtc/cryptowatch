"""宏观数据：纳指代理、链上净实现盈亏与 CDD、经济日历（规格第 8 节）。

这里只导出采集与解析；定时、落库与替换条目在 `build.py`。

用法（接线模块）::

    from market.p4.macro import (
        MacroHttp, MacroOptions, build_calendar, build_macro_sources, calendar_item,
        fallback_entries, load_calendar_fallback, load_macro_rules, nasdaq_item, onchain_items,
        unconnected_items,
    )

    rules = load_macro_rules(rules_dir)
    fallback = fallback_entries(load_calendar_fallback(rules_dir))
    options = MacroOptions.from_settings(settings)
    sources = build_macro_sources(MacroHttp(settings, clock), options, rules, binance)

    feed = await sources.qqq.fetch()                    # K 线写 bars_htf（symbol="QQQ"）
    days = await sources.bitview.fetch_daily()          # 写 onchain.* 序列；首次启动传更大的天数
    fetched = await sources.fetch_calendars(fallback, rules.calendar)

    view = build_calendar(kept_feeds, fallback, now_ms, rules.calendar)
    items = (*onchain_items(days, now_ms, rules.onchain),
             nasdaq_item(feed.bars_1h, now_ms, rules.qqq),
             calendar_item(view, now_ms, rules.calendar), *unconnected_items(rules))

端点依据、署名要求、夹具来历与未核实项见同目录 README.md。
"""

from market.p4.macro.bitview import BitviewCollector, OnchainDay
from market.p4.macro.calendar import (
    CalendarEntry,
    CalendarFeed,
    CalendarView,
    build_calendar,
    fallback_entries,
)
from market.p4.macro.items import calendar_item, nasdaq_item, onchain_items, unconnected_items
from market.p4.macro.qqq import QqqCollector, QqqFeed
from market.p4.macro.ruleset import MacroV2Rules, load_calendar_fallback, load_macro_rules
from market.p4.macro.sources import (
    CalendarFetch,
    MacroOptions,
    MacroSources,
    build_macro_sources,
)
from market.p4.macro.transport import MacroHttp

__all__ = [
    "BitviewCollector",
    "CalendarEntry",
    "CalendarFeed",
    "CalendarFetch",
    "CalendarView",
    "MacroHttp",
    "MacroOptions",
    "MacroSources",
    "MacroV2Rules",
    "OnchainDay",
    "QqqCollector",
    "QqqFeed",
    "build_calendar",
    "build_macro_sources",
    "calendar_item",
    "fallback_entries",
    "load_calendar_fallback",
    "load_macro_rules",
    "nasdaq_item",
    "onchain_items",
    "unconnected_items",
]
