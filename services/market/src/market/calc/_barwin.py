"""拐点 / 背离 / 套单计算器共用的序列小工具：入参校验、按时间取窗、量能倍数。

全部是纯函数：不碰时钟、网络、库，不改入参。取窗一律左闭右开，且只看调用方给定时刻之前开盘的条，
所以算某根 K 线的基线时不会把它自己或之后的条算进去（无未来函数）。
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Sequence
from typing import Final

from market.calc._bars import avg_volume
from market.domain import MarketKind, Venue
from market.domain_p2 import BarAgg, Timeframe

__all__ = ["DAY_MS", "HOUR_MS", "check_series", "open_times", "vol_rel", "window"]

HOUR_MS: Final = 3_600_000
DAY_MS: Final = 24 * HOUR_MS


def check_series(
    bars: Sequence[BarAgg],
    timeframe: Timeframe,
    *,
    venue: Venue | None = None,
    market: MarketKind | None = None,
) -> None:
    """校验一串聚合条：同一周期（可选：指定场所 / 市场）、按 `open_ms` 严格升序。

    Raises:
        ValueError: 周期 / 场所 / 市场不符，或没有严格升序（调用方的编程错误，不是数据缺口）。
    """
    prev_ms: int | None = None
    for bar in bars:
        if bar.timeframe != timeframe:
            raise ValueError(f"K 线周期不符: 需要 {timeframe}，收到 {bar.timeframe}")
        if venue is not None and bar.venue != venue:
            raise ValueError(f"K 线场所不符: 需要 {venue}，收到 {bar.venue}")
        if market is not None and bar.market != market:
            raise ValueError(f"K 线市场不符: 需要 {market}，收到 {bar.market}")
        if prev_ms is not None and bar.open_ms <= prev_ms:
            raise ValueError(f"K 线必须按 open_ms 严格升序: {prev_ms} 之后是 {bar.open_ms}")
        prev_ms = bar.open_ms


def open_times(bars: Sequence[BarAgg]) -> list[int]:
    """各条的 `open_ms`（升序），供 `window` 二分定位。"""
    return [bar.open_ms for bar in bars]


def window(
    bars: Sequence[BarAgg], opens: Sequence[int], start_ms: int, end_ms: int
) -> Sequence[BarAgg]:
    """`open_ms ∈ [start_ms, end_ms)` 的条；`opens` 必须是 `open_times(bars)`。"""
    return bars[bisect_left(opens, start_ms) : bisect_left(opens, end_ms)]


def vol_rel(
    bars: Sequence[BarAgg], opens: Sequence[int], bar: BarAgg, *, base_days: float, min_bars: int
) -> float | None:
    """`bar` 的成交量 ÷ 它开盘前 `base_days` 天同周期均量；基线不足（或均量为 0）返回 None。

    Args:
        bars: 与 `bar` 同一序列的已收盘条，升序。
        opens: `open_times(bars)`。
        bar: 被评估的那根；基线只取它开盘之前的条。
        base_days: 基线天数。
        min_bars: 基线窗口内至少要有的根数。
    """
    window_ms = round(base_days * DAY_MS)
    base = window(bars, opens, bar.open_ms - window_ms, bar.open_ms)
    average = avg_volume(base, before_ms=bar.open_ms, window_ms=window_ms, min_bars=min_bars)
    if average is None or average <= 0:
        return None
    return bar.vol_base / average
