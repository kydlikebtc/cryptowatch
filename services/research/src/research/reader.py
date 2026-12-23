"""研究库上的序列读取器：实现 `quant.series.SeriesReader`。"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import groupby

from quant.factors.metrics import is_registered
from quant.series import TF_MS, Bar, Point, Tf, bucket_open
from research.storage.series import SeriesRepo

__all__ = ["ResearchReader", "aggregate"]


def _total(values: Sequence[float | None]) -> float | None:
    """合计；有一项缺就整体为 None（不拿部分之和冒充）。"""
    present = [value for value in values if value is not None]
    return sum(present) if len(present) == len(values) else None


def _merge(open_ms: int, length_ms: int, bars: Sequence[Bar]) -> Bar:
    """把同一个桶里的条合成一根。`bars` 非空、按时刻升序。"""
    expected = length_ms // (bars[0].close_ms - bars[0].open_ms)
    return Bar(
        open_ms=open_ms,
        close_ms=open_ms + length_ms,
        open=bars[0].open,
        high=max(bar.high for bar in bars),
        low=min(bar.low for bar in bars),
        close=bars[-1].close,
        vol_base=sum(bar.vol_base for bar in bars),
        buy_base=_total([bar.buy_base for bar in bars]),
        sell_base=_total([bar.sell_base for bar in bars]),
        coverage=len(bars) / expected,
    )


def aggregate(bars: Sequence[Bar], tf: Tf, until_ms: int) -> tuple[Bar, ...]:
    """把更短周期的 K 线按 UTC 对齐向上聚合（周线从周一 00:00 起）。

    只输出收盘时刻 ≤ `until_ms` 的桶（没走完的不输出）。桶内缺条时照常聚合，
    `coverage` = 实有条数 ÷ 应有条数；任何一条的 `buy_base` / `sell_base` 为 None 时该桶的
    对应字段为 None。

    Args:
        bars: 同一序列、同一周期、按时刻升序。
        tf: 目标周期，必须是输入周期的整数倍。
        until_ms: 数据截至时刻。

    Raises:
        ValueError: 目标周期短于输入周期。
    """
    if not bars:
        return ()
    length_ms = TF_MS[tf]
    source_ms = bars[0].close_ms - bars[0].open_ms
    if length_ms < source_ms or length_ms % source_ms:
        raise ValueError(f"不能把 {source_ms // 60_000} 分钟的条聚合成 {tf}")
    if length_ms == source_ms:
        return tuple(bar for bar in bars if bar.close_ms <= until_ms)
    buckets = groupby(bars, key=lambda bar: bucket_open(bar.open_ms, tf))
    return tuple(
        _merge(open_ms, length_ms, tuple(group))
        for open_ms, group in buckets
        if open_ms + length_ms <= until_ms
    )


class ResearchReader:
    """按可得时刻读取研究库。15m / 1h 直接读表，4h / 1d / 1w 由 1h 聚合。

    只管「库里有什么」，不管「当时能不能知道」：因子一律在外面套 `AsOf(strict=True)` 再读。
    没有长历史的序列（见 `MetricSpec.history`）返回空，不抛异常。
    """

    def __init__(self, repo: SeriesRepo, symbol: str) -> None:
        self._repo = repo
        self._symbol = symbol

    @property
    def symbol(self) -> str:
        """标的 base 币种代号。"""
        return self._symbol

    def bars(self, venue: str, market: str, tf: Tf, start_ms: int, end_ms: int) -> tuple[Bar, ...]:
        """`close_ms ∈ (start_ms, end_ms]` 的已收盘 K 线，按 `open_ms` 升序；没有为空。"""
        if start_ms >= end_ms:
            return ()
        read = self._repo.read_bars
        if tf in ("15m", "1h"):
            return read(venue, market, self._symbol, tf, start_ms, end_ms)
        # 首桶的收盘在 start_ms 之后，但它可能在 start_ms 之前就开盘：从桶的开头读起才完整。
        first_ms = bucket_open(start_ms, tf)
        return aggregate(read(venue, market, self._symbol, "1h", first_ms, end_ms), tf, end_ms)

    def points(self, metric: str, start_ms: int, end_ms: int) -> tuple[Point, ...]:
        """`avail_ms ∈ (start_ms, end_ms]` 的点，按 `(avail_ms, ts_ms)` 升序；没有为空。

        Raises:
            ValueError: 序列名没有登记。
        """
        if not is_registered(metric):
            raise ValueError(f"序列未登记: {metric!r}")
        if start_ms >= end_ms:
            return ()
        return self._repo.read_points(metric, self._symbol, start_ms, end_ms)
