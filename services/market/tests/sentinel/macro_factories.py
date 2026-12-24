"""宏观哨兵测试共用的小工厂：日历事件、公布后的 1 分钟条、带宏观输入的快照。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from contract.macro import MacroEvent, MacroEventKind
from market.domain import Bar1m
from market.rules.macro_sentinels import load_macro_sentinel_rules
from market.rules.p2 import load_sentinel_rules
from market.sentinel.macro_facts import MacroFacts, ReleaseBars
from market.sentinel.types import SERIES_PERP_1H, EngineCfg, Snapshot

from .factories import DAY, MIN, T0, H, bar, snapshot

RELEASE = T0 + 13 * H + 30 * MIN
"""公布时刻：某天 13:30 UTC（美东冬令时 08:30）。"""
CHECKED = RELEASE - 5 * H
_TITLES: dict[MacroEventKind, str] = {
    "fomc": "议息会议声明", "cpi": "消费者价格指数", "nfp": "非农就业",
    "pce": "个人消费支出价格指数", "ppi": "生产者价格指数", "gdp": "国内生产总值",
}  # fmt: skip


def macro_cfg() -> EngineCfg:
    return load_macro_sentinel_rules(load_sentinel_rules())


def macro_event(
    kind: MacroEventKind = "cpi", ts_ms: int = RELEASE, *, verified: bool = True,
    tentative: bool = False, **changes: Any,
) -> MacroEvent:  # fmt: skip
    fields: dict[str, Any] = {
        "id": f"{kind}-{ts_ms // DAY}", "kind": kind, "title": _TITLES[kind], "ts_ms": ts_ms,
        "importance": "med" if kind in ("ppi", "gdp") else "high", "tentative": tentative,
        "verified": verified, "verified_ms": CHECKED if verified else None, "source": "统计机构",
    }  # fmt: skip
    return MacroEvent(**{**fields, **changes})


def minute(open_ms: int, open_px: float, close: float, vol: float = 10.0) -> Bar1m:
    return Bar1m(
        "binance", "perp", "BTC", open_ms, open_px, max(open_px, close) + 5,
        min(open_px, close) - 5, close, vol, None, None,
    )  # fmt: skip


def minutes(
    start_ms: int, count: int = 15, *, first: float = 97_000.0, step: float = 0.0,
    vol: float = 10.0,
) -> tuple[Bar1m, ...]:  # fmt: skip
    """`start_ms` 起连续 `count` 根，每根收盘比开盘高 `step` 美元。"""
    return tuple(
        minute(start_ms + i * MIN, first + i * step, first + (i + 1) * step, vol)
        for i in range(count)
    )


def release_bars(
    ts_ms: int = RELEASE, *, step: float = -20.0, vol: float = 30.0, base_vol: float = 10.0,
    base_days: int = 30,
) -> ReleaseBars:  # fmt: skip
    base = tuple(minutes(ts_ms - day * DAY, vol=base_vol) for day in range(1, base_days + 1))
    return ReleaseBars(ts_ms, minutes(ts_ms, step=step, vol=vol), base)


def hourly(before_ms: int = RELEASE, count: int = 24) -> dict[str, list[Any]]:
    """`before_ms` 所在小时之前的 1H 条，每根高低差 400 美元（ATR 恰为 400）。"""
    top = before_ms // H * H
    rows = [bar("1h", top - i * H, high=97_200.0, low=96_800.0) for i in range(count, 0, -1)]
    return {SERIES_PERP_1H: rows}


def macro_snapshot(
    ts_ms: int, events: Sequence[MacroEvent], releases: Sequence[ReleaseBars] = (), **fields: Any
) -> Snapshot:
    facts = MacroFacts(tuple(events), tuple(releases))
    return snapshot(ts_ms, **{"bars": hourly(), "macro": facts, **fields})
