"""P6 新增的领域类型：逐笔公开成交、官方小时主动买卖量、成交回补的批次记录、残缺的成交流桶。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from market.domain import MarketKind, Venue

__all__ = ["FillStatus", "ShortBucket", "TakerHour", "TradeFillBatch", "TradePrint"]


@dataclass(frozen=True, slots=True)
class TradePrint:
    """公开成交接口里的一笔。

    Attributes:
        trade_id: 场所内逐笔 +1 的成交编号；「中间没有缺」靠它证明。
        ts_ms: 成交时刻，UTC 毫秒。
        base: 成交量，标的币数量。
        taker_buy: taker 是否为买方（与实时成交流同口径）。
    """

    trade_id: int
    ts_ms: int
    base: float
    taker_buy: bool


@dataclass(frozen=True, slots=True)
class TakerHour:
    """交易所公布的一个整点小时的主动买卖量，标的币数量。

    与逐分钟的 `Bar1m.buy_base` 不是同一个来源：分钟值由成交流逐笔累加，小时值是交易所的统计。
    只在分钟不齐时顶上，两者不混加。
    """

    venue: Venue
    market: MarketKind
    symbol: str
    open_ms: int
    buy_base: float
    sell_base: float

    @property
    def net_base(self) -> float:
        return self.buy_base - self.sell_base


@dataclass(frozen=True, slots=True)
class ShortBucket:
    """标着完整、成交量却明显少于同一分钟 1m K 线的成交流桶：漏了成交。

    Attributes:
        open_ms: 哪一分钟。
        short_base: 比 K 线少多少，标的币数量，恒为正。
    """

    open_ms: int
    short_base: float


FillStatus = Literal["done", "rejected"]


@dataclass(frozen=True, slots=True)
class TradeFillBatch:
    """成交回补的一批：补了哪一段、依据哪些成交、比对偏差多少。

    Attributes:
        start_ms / end_ms: 覆盖的分钟，左闭右开。
        status: `done` 已写入；`rejected` 整批没写：与实时完整桶对不上，或者连同两侧余量，过半分钟
            与 1m K 线对不上。
        first_trade_id / last_trade_id: 用到的成交编号范围（含两侧用来比对的几分钟；闭区间，
            中间没有缺号）。
        trades: `[start_ms, end_ms)` 里的成交笔数。
        written: 实际写入的分钟数（已有完整桶的分钟不写）。
        overlap_minutes: 与实时完整桶比对了几分钟；附近没有可比的为 0。
        overlap_dev_pct: 与实时完整桶的合计偏差，百分数；没有可比的为 None。
        volume_dev_pct: 与 1m K 线成交量的合计偏差，百分数。只作记录：交易所个别 K 线不准，
            写入了的也可能不小。
        checked_ms: 做完这一批的时刻。
        retry_ms: 在这之前不再碰这一段。
    """

    venue: Venue
    market: MarketKind
    symbol: str
    start_ms: int
    end_ms: int
    status: FillStatus
    first_trade_id: int
    last_trade_id: int
    trades: int
    written: int
    overlap_minutes: int
    overlap_dev_pct: float | None
    volume_dev_pct: float
    checked_ms: int
    retry_ms: int
