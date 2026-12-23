"""测试用的内存读取器：按规格的左开右闭窗口从元组里切片。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from quant.series import TF_MS, Bar, Point, Tf

BarKey = tuple[str, str, Tf]


def make_bar(
    open_ms: int,
    close: float,
    *,
    tf: Tf = "1h",
    vol: float = 10.0,
    buy: float | None = 6.0,
    coverage: float = 1.0,
) -> Bar:
    """一根开高低收都围着 `close` 的条；`buy=None` 表示没有买卖量。"""
    return Bar(
        open_ms=open_ms,
        close_ms=open_ms + TF_MS[tf],
        open=close,
        high=close * 1.01,
        low=close * 0.99,
        close=close,
        vol_base=vol,
        buy_base=buy,
        sell_base=None if buy is None else vol - buy,
        coverage=coverage,
    )


@dataclass(frozen=True)
class FakeReader:
    """内存读取器（满足 `SeriesReader`）。"""

    symbol: str = "BTC"
    bar_series: Mapping[BarKey, Sequence[Bar]] = field(default_factory=dict)
    point_series: Mapping[str, Sequence[Point]] = field(default_factory=dict)

    def bars(self, venue: str, market: str, tf: Tf, start_ms: int, end_ms: int) -> tuple[Bar, ...]:
        series = self.bar_series.get((venue, market, tf), ())
        return tuple(b for b in series if start_ms < b.close_ms <= end_ms)

    def points(self, metric: str, start_ms: int, end_ms: int) -> tuple[Point, ...]:
        series = self.point_series.get(metric, ())
        picked = [p for p in series if start_ms < p.avail_ms <= end_ms]
        return tuple(sorted(picked, key=lambda p: (p.avail_ms, p.ts_ms)))
