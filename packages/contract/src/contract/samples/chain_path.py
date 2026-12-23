"""P3 样例的行情底座：近 7 天的 1 分钟条、5 分钟 OI、强平额（确定性生成，虚构但量级真实）。

故事线与 P1 / P2 样例一致（同一时刻、同一现价、相同的箱体高低点与 14 小时前的急跌）。全景图各视图、
HL 动向事件的成交价都从这里取，所以跨视图、跨块自洽。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from itertools import pairwise
from typing import Final

from contract.samples import terminal_data as td
from contract.samples.data import GENERATED_MS

MINUTE_MS: Final = 60_000
MINUTES: Final = 7 * 24 * 60
OI_STEP_MIN: Final = 5

# (距生成时刻的小时数, 价格)
_WAYPOINTS: Final = (
    (168.0, 93_900.0), (150.0, 93_100.0), (130.0, 94_300.0), (112.0, 94_700.0), (109.0, 95_700.0),
    (98.0, 98_180.0), (90.0, 97_300.0), (70.0, 96_500.0), (62.0, 96_900.0), (50.0, 95_880.0),
    (40.0, 97_400.0), (30.0, 98_520.0), (22.0, 97_900.0), (14.5, 97_560.0), (14.0, 96_650.0),
    (10.0, 97_050.0), (6.0, 97_120.0), (5.0, 97_290.0), (3.0, 97_460.0), (1.5, 97_350.0),
    (0.0, td.PRICE),
)  # fmt: skip
# 三所 OI 合计（单边）：(距生成时刻的小时数, 币数量)。Bybit 取 P1 样例接口值（双边之和）的一半。
OI_NOW_BTC: Final = 88_420.0 + 54_310.0 / 2 + 31_870.0
_OI_WAYPOINTS: Final = (
    (168.0, OI_NOW_BTC - 6_900.0), (109.0, OI_NOW_BTC - 5_200.0), (98.0, OI_NOW_BTC - 2_700.0),
    (50.0, OI_NOW_BTC - 4_600.0), (30.0, OI_NOW_BTC - 1_900.0), (24.0, OI_NOW_BTC - 3_174.0),
    (14.5, OI_NOW_BTC - 1_150.0), (13.5, OI_NOW_BTC - 3_300.0), (5.0, OI_NOW_BTC - 1_400.0),
    (0.0, OI_NOW_BTC),
)  # fmt: skip
# 强平爆发：(距生成时刻的小时数, 持续分钟, 多头被强平百万美元, 空头被强平百万美元)
_LIQ_BURSTS: Final = (
    (109.0, 8, 0.4, 11.2), (50.2, 6, 7.8, 0.6), (14.1, 5, 16.9, 1.5), (5.0, 4, 0.3, 3.6),
    (0.4, 2, 0.8, 0.2),
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class PathBar:
    """一根样例 1 分钟条；`net` 是主动净量，`liq_*` 是百万美元。"""

    open_ms: int
    open: float
    high: float
    low: float
    close: float
    vol: float
    net: float
    liq_long_m: float
    liq_short_m: float


def _noise(i: int, salt: int) -> float:
    """[-1, 1) 的确定性伪随机数（整数散列，不依赖 random 的实现）。"""
    x = (i * 2_654_435_761 + salt * 40_503) & 0xFFFF_FFFF
    x = ((x ^ (x >> 15)) * 2_246_822_519) & 0xFFFF_FFFF
    return (x >> 8) / (1 << 23) - 1.0


def _interp(points: tuple[tuple[float, float], ...], ago_h: float) -> float:
    for (h0, v0), (h1, v1) in pairwise(points):
        if h1 <= ago_h <= h0:
            return v1 + (v0 - v1) * (ago_h - h1) / (h0 - h1)
    raise ValueError(f"超出样例范围: {ago_h}")  # pragma: no cover - 调用方只传窗口内的时刻


def _close(i: int) -> float:
    """第 i 分钟（0 起，最后一根是 MINUTES − 1）的收盘价。"""
    ago_h = (MINUTES - 1 - i) / 60
    if i == MINUTES - 1:
        return td.PRICE
    wave = 60.0 * math.sin(i / 37.0) + 35.0 * math.sin(i / 9.0)
    return round(_interp(_WAYPOINTS, ago_h) + wave * min(1.0, ago_h) + 12.0 * _noise(i, 1), 1)


def _liq(i: int) -> tuple[float, float]:
    minute_ago = MINUTES - i
    for hours, length, long_m, short_m in _LIQ_BURSTS:
        first = round(hours * 60)
        if first - length < minute_ago <= first:
            return long_m / length, short_m / length
    quiet = _noise(i, 5)
    return (0.03 if quiet > 0.8 else 0.0), (0.02 if quiet < -0.8 else 0.0)


@lru_cache(maxsize=1)
def path_bars() -> tuple[PathBar, ...]:
    """近 7 天的 10,080 根 1 分钟条，升序；最后一根的收盘价等于样例现价。"""
    bars: list[PathBar] = []
    prev = _close(0)
    for i in range(MINUTES):
        close = _close(i)
        spread = 6.0 + 9.0 * (1 + _noise(i, 2))
        vol = round(42.0 + 26.0 * (1 + _noise(i, 3)) + 0.9 * abs(close - prev), 3)
        lean = max(-0.45, min(0.45, (close - prev) / 90.0 + 0.22 * _noise(i, 4)))
        long_m, short_m = _liq(i)
        bars.append(
            PathBar(
                open_ms=GENERATED_MS - (MINUTES - i) * MINUTE_MS,
                open=prev,
                high=round(max(prev, close) + spread, 1),
                low=round(min(prev, close) - spread, 1),
                close=close,
                vol=vol,
                net=round(vol * lean, 3),
                liq_long_m=long_m,
                liq_short_m=short_m,
            )
        )
        prev = close
    return tuple(bars)


@lru_cache(maxsize=1)
def oi_points() -> tuple[tuple[int, float], ...]:
    """5 分钟网格上的三所 OI 合计 `(ts_ms, btc)`，升序，含两端；最后一点等于 `OI_NOW_BTC`。"""
    steps = MINUTES // OI_STEP_MIN
    points = []
    for i in range(steps + 1):
        ago_h = (steps - i) * OI_STEP_MIN / 60
        jitter = 0.0 if i == steps else 28.0 * _noise(i, 6)
        ts_ms = GENERATED_MS - (steps - i) * OI_STEP_MIN * MINUTE_MS
        points.append((ts_ms, round(_interp(_OI_WAYPOINTS, ago_h) + jitter, 1)))
    return tuple(points)


def bar_at(ago_min: int) -> PathBar:
    """`ago_min` 分钟前开盘的那根 1 分钟条（1 是最近一根）。"""
    return path_bars()[MINUTES - ago_min]


def typical(bar: PathBar) -> float:
    """典型价 (高 + 低 + 收) ÷ 3，保留 1 位小数。"""
    return round((bar.high + bar.low + bar.close) / 3, 1)
