"""拐点 / 背离 / 套单测试共用的造数工具：按周期对齐的聚合条、OI 快照、缩小窗口的规则。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from market.calc._bars import bucket_start
from market.domain import MarketKind, OiSnap, Venue
from market.domain_p2 import TIMEFRAME_MS, BarAgg, Timeframe
from market.rules.p2 import load_structure_rules
from market.rules.structure_model import StructureRules

H = 3_600_000
D = 24 * H
ANCHOR = 1_797_638_400_000  # 2026-12-18 00:00 UTC
RULES = load_structure_rules()


def t0(timeframe: Timeframe) -> int:
    """测试序列第 0 根的开盘时刻（按该周期对齐；周线落在周一）。"""
    return bucket_start(ANCHOR, timeframe)


def open_ms(index: int, timeframe: Timeframe = "4h") -> int:
    return t0(timeframe) + index * TIMEFRAME_MS[timeframe]


def mk(
    index: int,
    close: float,
    *,
    tf: Timeframe = "4h",
    half: float = 5.0,
    high: float | None = None,
    low: float | None = None,
    open_: float | None = None,
    vol: float = 100.0,
    net: float | None = 0.0,
    venue: Venue = "binance",
    market: MarketKind = "perp",
) -> BarAgg:
    """第 `index` 根聚合条。

    缺省 `high / low = close ± half`、`open = close`；`net` 是主动净买量（买 − 卖），
    None 表示这根没有买卖量。
    """
    buy = None if net is None else (vol + net) / 2
    sell = None if net is None else (vol - net) / 2
    return BarAgg(
        venue, market, "BTC", tf, open_ms(index, tf),
        close if open_ is None else open_,
        close + half if high is None else high,
        close - half if low is None else low,
        close, vol, buy, sell, TIMEFRAME_MS[tf] // 60_000,
    )  # fmt: skip


def series(closes: Sequence[float], **kwargs: Any) -> list[BarAgg]:
    """按收盘价序列造一串连续的条（其余参数同 `mk`）。"""
    return [mk(i, close, **kwargs) for i, close in enumerate(closes)]


def oi_at(ts_ms: int, oi_base: float, venue: Venue = "binance") -> OiSnap:
    return OiSnap(venue, "BTC", ts_ms, oi_base, oi_base * 100_000.0)


def with_rules(section: str, **changes: Any) -> StructureRules:
    """改掉默认规则某一节里的几个阈值（测试用更短的窗口）。"""
    part = getattr(RULES, section).model_copy(update=changes)
    return RULES.model_copy(update={section: part})


def patched(rules: StructureRules, updates: Mapping[str, Any]) -> StructureRules:
    """改顶层字段（如 `atr_period`）。"""
    return rules.model_copy(update=dict(updates))
