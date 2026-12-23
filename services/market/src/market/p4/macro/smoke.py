"""冒烟脚本（不进 CI）：真实各拉一次已启用的宏观来源，输出结构化摘要与拼好的条目。

    RELAY_INGEST_SECRET=<任意非占位值> uv run python -m market.p4.macro.smoke

只访问公开只读接口，缺省 8 个请求（币安 2、Bybit 2、Bitview 1、经济分析局 1、美联储 2）。
Bybit 平时是备用，这里也单独拉一次，确认备用那一路真的能用。劳工统计局按服务的规矩来：
没有同时启用 `bls` 并配置 `MARKET_HTTP_CONTACT` 就不请求。需要代理时设置 `MARKET_HTTP_PROXY`。
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Final

from common.clock import Clock, SystemClock
from common.logging import configure, get_logger
from market.collectors.cex.factory_rest import build_binance_rest
from market.config import ConfigError, Settings, load_settings
from market.domain import BarHtf
from market.p4.macro.bitview import OnchainDay
from market.p4.macro.calendar import CalendarEntry, build_calendar, fallback_entries
from market.p4.macro.items import calendar_item, nasdaq_item, onchain_items
from market.p4.macro.qqq import build_bybit_qqq, build_qqq, close_ms
from market.p4.macro.ruleset import MacroV2Rules, load_calendar_fallback, load_macro_rules
from market.p4.macro.sources import MacroOptions, MacroSources, build_macro_sources
from market.p4.macro.transport import MacroHttp, Sleep

__all__ = ["main", "run_all"]

_log = get_logger(__name__)
_EXIT_CONFIG: Final = 2
_MIN_MS: Final = 60_000

Summary = dict[str, Any]


async def _probe(name: str, run: Callable[[], Awaitable[Summary]]) -> Summary:
    """跑一项；任何异常都写进摘要，不影响其余各项。"""
    try:
        return {"probe": name, "ok": True, **await run()}
    except Exception as exc:  # 冒烟脚本：记下失败原因，继续跑下一项
        _log.exception("macro_smoke_failed", probe=name)
        return {"probe": name, "ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _bars(bars: Sequence[BarHtf], now_ms: int) -> Summary:
    last = bars[-1]
    return {
        "bars": len(bars),
        "close": last.close,
        "age_min": round((now_ms - close_ms(last)) / _MIN_MS, 1),
    }


async def _qqq(sources: MacroSources, clock: Clock) -> Summary:
    if sources.qqq is None:
        return {"skipped": True}
    feed = await sources.qqq.fetch()
    now_ms = clock.now_ms()
    item = nasdaq_item(feed.bars_1h, now_ms, sources.rules.qqq)
    return {
        "venue": feed.venue,
        "switched_because": feed.switched_because,
        "bars_1h": _bars(feed.bars_1h, now_ms),
        "bars_1d": len(feed.bars_1d),
        "item": item.model_dump(),
    }


async def _bybit(deps: MacroHttp, rules: MacroV2Rules, cycle_s: int) -> Summary:
    """把备用那一路当首选跑一遍。"""
    client = build_bybit_qqq(deps, cycle_s=cycle_s)
    collector = build_qqq(deps, rules.qqq, client, cycle_s=cycle_s, fallback=client)
    try:
        feed = await collector.fetch()
        now_ms = deps.clock.now_ms()
        return {
            "venue": feed.venue,
            "bars_1h": _bars(feed.bars_1h, now_ms),
            "bars_1d": len(feed.bars_1d),
        }
    finally:
        await collector.aclose()


def _days(days: Sequence[OnchainDay], now_ms: int, rules: MacroV2Rules) -> Summary:
    items = onchain_items(days, now_ms, rules.onchain)
    return {"points": len(days), "items": [item.model_dump() for item in items]}


async def _bitview(sources: MacroSources, clock: Clock) -> Summary:
    if sources.bitview is None:
        return {"skipped": True}
    days = await sources.bitview.fetch_daily()
    return _days(days, clock.now_ms(), sources.rules)


async def _calendar(
    sources: MacroSources, clock: Clock, fallback: Sequence[CalendarEntry]
) -> Summary:
    rules = sources.rules.calendar
    fetched = await sources.fetch_calendars(fallback, rules)
    now_ms = clock.now_ms()
    view = build_calendar(fetched.feeds, fallback, now_ms, rules)
    errors: Mapping[str, str] = fetched.errors
    return {
        "ok": not errors,
        "feeds": {feed.source: len(feed.entries) for feed in fetched.feeds},
        "errors": dict(errors),
        "next_high_ms": view.next_high_ms,
        "item": calendar_item(view, now_ms, rules).model_dump(),
        "events": [event.model_dump() for event in view.events],
    }


async def run_all(
    settings: Settings, *, clock: Clock | None = None, sleep: Sleep = asyncio.sleep
) -> list[Summary]:
    """并发跑各项探测并关闭连接；`clock` / `sleep` 供测试注入。"""
    now = clock if clock is not None else SystemClock()
    deps = MacroHttp(settings, now, sleep)
    options = MacroOptions.from_settings(settings)
    rules = load_macro_rules(settings.p4_rules_dir)
    fallback = fallback_entries(load_calendar_fallback(settings.p4_rules_dir))
    binance = build_binance_rest(settings, clock=now, sleep=sleep)
    sources = build_macro_sources(deps, options, rules, binance)
    try:
        results = await asyncio.gather(
            _probe("qqq", lambda: _qqq(sources, now)),
            _probe("qqq_bybit", lambda: _bybit(deps, rules, options.interval_s)),
            _probe("bitview", lambda: _bitview(sources, now)),
            _probe("calendar", lambda: _calendar(sources, now, fallback)),
        )
        health = {item.source: item.ok for item in sources.health()}
        return [*results, {"probe": "health", "ok": all(health.values()), "sources": health}]
    finally:
        await sources.aclose()
        await binance.aclose()


def main(*, clock: Clock | None = None) -> int:
    """命令行入口：全部通过返回 0，有失败返回 1，配置错误返回 2。"""
    configure("market-macro-smoke", stream=sys.stdout)
    try:
        settings = load_settings()
    except ConfigError:
        return _EXIT_CONFIG
    summaries = asyncio.run(run_all(settings, clock=clock))
    for summary in summaries:
        _log.info("macro_smoke_summary", **summary)
    return 0 if all(summary["ok"] for summary in summaries) else 1


if __name__ == "__main__":
    sys.exit(main())
