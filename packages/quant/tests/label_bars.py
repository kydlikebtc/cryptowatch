"""标签与事后表现测试共用的 15m 条构造器。"""

from __future__ import annotations

from collections.abc import Iterable

from quant.series import DAY_MS, HOUR_MS, TF_MS, Bar

Q_MS = TF_MS["15m"]
T = 20_000 * DAY_MS + 8 * HOUR_MS
"""某天 08:00 UTC，是正式格。"""


def bar15(
    open_ms: int, open_: float, high: float | None = None, low: float | None = None,
    close: float | None = None,
) -> Bar:  # fmt: skip
    """一根 15m 条；没给的价格等于开盘价。"""
    return Bar(
        open_ms=open_ms,
        close_ms=open_ms + Q_MS,
        open=open_,
        high=open_ if high is None else high,
        low=open_ if low is None else low,
        close=open_ if close is None else close,
        vol_base=1.0,
        buy_base=None,
        sell_base=None,
        coverage=1.0,
    )


def flat_bars(start_ms: int, count: int, price: float = 100.0) -> tuple[Bar, ...]:
    """从 `start_ms` 起连续 `count` 根价格不动的条。"""
    return tuple(bar15(start_ms + i * Q_MS, price) for i in range(count))


def path_bars(start_ms: int, closes: Iterable[float], first_open: float = 100.0) -> tuple[Bar, ...]:
    """按给定收盘价连成的条：开盘等于上一根收盘，高低就是开收两端。"""
    bars: list[Bar] = []
    price = first_open
    for i, close in enumerate(closes):
        high, low = max(price, close), min(price, close)
        bars.append(bar15(start_ms + i * Q_MS, price, high, low, close))
        price = close
    return tuple(bars)


def without(bars: tuple[Bar, ...], *indexes: int) -> tuple[Bar, ...]:
    """去掉指定下标的条，模拟缺口。"""
    return tuple(bar for i, bar in enumerate(bars) if i not in indexes)
