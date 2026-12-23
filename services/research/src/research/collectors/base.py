"""采集器的公共协议：一页一页往后翻，翻到哪、写没写库由回补流程负责。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from quant.series import Bar, Point
from research.storage.series import StoredTf

__all__ = ["BarSeries", "HistorySource", "Page", "PointSeries", "SeriesKey"]


@dataclass(frozen=True, slots=True)
class BarSeries:
    """一条 K 线序列。`market`: "perp" / "spot" / "mark"。"""

    venue: str
    market: str
    tf: StoredTf

    @property
    def key(self) -> str:
        """游标与状态表里的名字。"""
        return f"bars:{self.venue}:{self.market}:{self.tf}"


@dataclass(frozen=True, slots=True)
class PointSeries:
    """一条点序列；`metric` 是 `quant.factors.metrics` 登记过的完整名字。"""

    metric: str

    @property
    def key(self) -> str:
        """游标与状态表里的名字。"""
        return f"points:{self.metric}"


SeriesKey = BarSeries | PointSeries


@dataclass(frozen=True, slots=True)
class Page:
    """一页结果。

    Attributes:
        bars / points: 按时刻升序；K 线序列只填 `bars`，点序列只填 `points`。未收盘的条不许放进来。
        next_ms: 下一页从哪个时刻继续；None 表示已翻到请求区间的末尾。不为 None 时必须严格大于
            本次请求的 `start_ms`，否则回补流程会判为死循环并报错。
    """

    bars: tuple[Bar, ...]
    points: tuple[Point, ...]
    next_ms: int | None


class HistorySource(Protocol):
    """一个来源（通常是一个交易所）的长历史采集器。"""

    @property
    def name(self) -> str:
        """来源名，即 `backfill --source` 的取值，如 "binance"。"""
        ...

    def series(self, symbol: str) -> tuple[SeriesKey, ...]:
        """该来源能提供的全部序列。"""
        ...

    async def fetch(self, symbol: str, series: SeriesKey, start_ms: int, end_ms: int) -> Page:
        """取 `[start_ms, end_ms)` 里最早的一页（按 `open_ms` / `ts_ms`）。

        Raises:
            BackfillError: 限流 / 封禁、响应结构不对或重试用尽。
        """
        ...

    async def aclose(self) -> None:
        """关闭网络客户端。"""
        ...
