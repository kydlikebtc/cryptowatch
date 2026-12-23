"""全景计算器测试的公用构造器与独立对拍实现（刻意写得笨，不复用被测代码）。"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from chain.calc.panorama import PanoramaInputs
from chain.domain import CexVenue, HlTrackedTrade, LiqMinute, MktBar1m, TakerSide
from chain.rules import PanoramaRules, load_panorama_rules
from chain.testing import BASE_PRICE, NOW_MS, synthetic_address
from contract import PanoramaBlock, PanoramaView

MIN: Final = 60_000
SLOT: Final = 5 * MIN
PERP: Final = "binance.perp"
SPOT: Final = "binance.spot"


def rules(**overrides: Any) -> PanoramaRules:
    """包内默认规则；`overrides` 覆盖顶层字段。"""
    return load_panorama_rules().model_copy(update=overrides)


def bar(
    open_ms: int,
    ohlc: tuple[float, float, float, float],
    *,
    net: float | None = 1.0,
    vol: float = 10.0,
    market: str = "perp",
    venue: str = "binance",
) -> MktBar1m:
    """一根 1 分钟条；`net` 为 None 表示没有买卖量。"""
    buy = None if net is None else (vol + net) / 2
    sell = None if net is None else (vol - net) / 2
    kind: Any = market
    return MktBar1m(venue, kind, "BTC", open_ms, *ohlc, vol, buy, sell)


def walk_bars(
    minutes: int, *, end_ms: int = NOW_MS, market: str = "perp", seed: int = 1, amp: float = 180.0
) -> tuple[MktBar1m, ...]:
    """到 `end_ms` 为止连续 `minutes` 根确定性的 1 分钟条，价格与净量都有起伏。"""
    out: list[MktBar1m] = []
    prev = BASE_PRICE
    for i in range(minutes):
        close = BASE_PRICE + 900 * math.sin(i / 211 + seed) + 140 * math.sin(i * 1.7 + seed)
        high = max(prev, close) + amp * abs(math.sin(i * 0.9))
        low = min(prev, close) - amp * abs(math.cos(i * 0.7))
        net = round(4 * math.sin(i * 0.37 + seed) + 2 * math.sin(i / 90), 3)
        ohlc = (round(prev, 1), round(high, 1), round(low, 1), round(close, 1))
        open_ms = end_ms - (minutes - i) * MIN
        out.append(bar(open_ms, ohlc, net=net, vol=10 + (i % 7), market=market))
        prev = close
    return tuple(out)


def inputs(**overrides: Any) -> PanoramaInputs:
    """什么数据都没有的输入；用关键字覆盖。"""
    fields: dict[str, Any] = {
        "symbol": "BTC",
        "now_ms": NOW_MS,
        "bars": {},
        "oi": {},
        "venues": ("binance",),
        "tracked_trades": (),
        "liq_minutes": (),
        "big_cells": (),
        "big_since_ms": None,
        **overrides,
    }
    return PanoramaInputs(**fields)


def tracked(
    ts_ms: int,
    side: TakerSide,
    size: float,
    prev: float,
    *,
    price: float = BASE_PRICE,
    tid: int = 1,
) -> HlTrackedTrade:
    """被追踪地址的一笔成交；动作字段按成交前后的仓位填。"""
    new = prev + size if side == "buy" else prev - size
    if prev == 0:
        action = "open"
    elif new == 0:
        action = "close"
    elif prev * new < 0:
        action = "flip"
    else:
        action = "add" if abs(new) > abs(prev) else "reduce"
    kind: Any = action
    return HlTrackedTrade(tid, synthetic_address(tid), "BTC", ts_ms, side, kind, size, price, prev)


def liq(
    open_ms: int,
    long_usd: float,
    short_usd: float,
    *,
    venue: CexVenue = "bybit",
    complete: bool = True,
    lower_bound: bool = False,
) -> LiqMinute:
    """一个强平桶。"""
    return LiqMinute(venue, "BTC", open_ms, long_usd, short_usd, complete, lower_bound)


def view(block: PanoramaBlock, view_id: str) -> PanoramaView:
    """按名字取视图。"""
    return next(v for v in block.views if v.id == view_id)


def naive_candles(
    bars: Sequence[MktBar1m], start_ms: int, col_ms: int, cols: int
) -> list[tuple[int, float, float, float, float, float]]:
    """逐列扫全表的 K 线聚合。"""
    out = []
    for col in range(cols):
        left = start_ms + col * col_ms
        group = [b for b in bars if left <= b.open_ms < left + col_ms]
        if group:
            high, low = max(b.high for b in group), min(b.low for b in group)
            volume = sum(b.vol_base for b in group)
            out.append((left, group[0].open, high, low, group[-1].close, volume))
    return out


def column_sums(
    cells: Sequence[tuple[Any, ...]], value: Callable[[tuple[Any, ...]], float]
) -> Mapping[int, float]:
    """列下标 → 该列单元取值之和。"""
    out: dict[int, float] = {}
    for cell in cells:
        out[cell[0]] = out.get(cell[0], 0.0) + value(cell)
    return out
