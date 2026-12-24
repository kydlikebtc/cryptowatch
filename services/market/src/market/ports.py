"""端口（Protocol）：采集器与存储的边界。

本文件在地基阶段定稿，**不许改签名**。实现方只实现自己场所真正支持的能力协议——
不支持的能力就不实现对应的 Protocol（不要写一个抛 `NotImplementedError` 的方法）；
运行时用 `isinstance(collector, OiSource)` 这类检查来决定调不调（全部是 `runtime_checkable`）。

各场所应实现的能力（P1）：

| 场所          | Klines1m    | KlinesHtf | Oi | Funding | Prices | Book | 成交流 | 实时价流 |
|---------------|-------------|-----------|----|---------|--------|------|--------|----------|
| binance       | spot + perp | perp      | Y  | Y       | Y      | spot | -      | perp     |
| binance_coinm | perp        | -         | Y  | -       | -      | -    | -      | -        |
| bybit         | perp        | -         | Y  | Y       | Y      | -    | perp   | -        |
| okx           | perp        | -         | Y  | Y       | Y      | -    | perp   | -        |
| coinbase      | spot        | -         | -  | -       | Y      | spot | spot   | -        |

币安的主动买卖量由 K 线自带，不需要成交流（`TradeStream`）；实时价流即 `PriceStream`。
另有三个专用协议：hyperliquid 实现 `HlCollector`（一次请求拿到 OI / 费率 / 价格），
deribit 实现 `OptionsCollector`，defillama 实现 `MacroCollector`。
币安、币安币本位、Bybit、OKX 另实现 `OiHistorySource`（P5 新增，定义在 `market.ports_p5`；
hyperliquid 没有历史接口，不实现）。

P6 新增（定义在 `market.ports_p6`，由使用方直接引用）：coinbase 实现 `TradeHistorySource`，okx 实现
`TakerHourSource`；币安币本位补上带主动买入量的 1m K 线（只供持仓归因）。

P2 新增：币安、Bybit 的强平流实现 `LiqStream`；deribit 另实现 `DvolHistorySource`（核实不了历史
接口就不实现，助推因子 `O_dvol_pct` 相应为 `available=false`）；币安的 `KlinesHtfSource` 扩到 "1w"。
`Store` 增加强平桶、哨兵事件、计算器状态、推送投递记录、DVOL 历史、交割日痛点历史的读写。
这些 P2 协议定义在 `market.ports_p2`（本文件再导出），约定与本文件相同。

采集器通用约定：
- 所有 `fetch_*` 只访问公开只读接口；失败抛 `netkit.CollectorError` 的子类，不返回半截数据。
- `symbol` 是 base 币种代号（"BTC"），合约名由采集器自己拼。
- 返回的序列按时间**升序**；K 线只返回**已收盘**的条。
- `health()` 是纯读取，不发请求；`aclose()` 释放连接，可重复调用。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Protocol, runtime_checkable

from market.domain import (
    Bar1m,
    BarHtf,
    BookSnap,
    ClosePoint,
    DvolPoint,
    FlowHour,
    FundingSnap,
    HlAssetCtx,
    HtfInterval,
    LastPrice,
    MarketKind,
    OiSnap,
    OptionChain,
    PriceSnap,
    SourceHealth,
    StablecoinCap,
    TradeBucket,
    Venue,
)
from market.ports_p2 import DvolHistorySource, LiqStream, P2Store
from market.ports_p5 import OiHistorySource

__all__ = [
    "BookSource",
    "Collector",
    "DvolHistorySource",
    "FundingSource",
    "HlCollector",
    "Klines1mSource",
    "KlinesHtfSource",
    "LiqStream",
    "MacroCollector",
    "OiHistorySource",
    "OiSource",
    "OptionsCollector",
    "P2Store",
    "PriceSource",
    "PriceStream",
    "RestCollector",
    "Store",
    "TradeStream",
]


@runtime_checkable
class Collector(Protocol):
    """所有采集器（REST 与 WS）的公共部分。"""

    @property
    def venue(self) -> Venue:
        """场所。"""
        ...

    def health(self) -> SourceHealth:
        """该采集器对应数据源的健康状态，`source` 形如 "bybit.rest"、"binance.ws"。"""
        ...

    async def aclose(self) -> None:
        """释放连接。"""
        ...


RestCollector = Collector
"""按场所的 REST 采集器：`Collector` 加上它支持的若干 `*Source` 能力协议。"""


@runtime_checkable
class Klines1mSource(Protocol):
    """能提供 1 分钟 K 线（含历史回补）。"""

    @property
    def kline_markets(self) -> frozenset[MarketKind]:
        """支持 1m K 线的市场；用不在其中的 market 调用是编程错误（抛 `ValueError`）。"""
        ...

    async def fetch_klines_1m(
        self, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> list[Bar1m]:
        """`open_ms ∈ [start_ms, end_ms)` 的已收盘 1m 条，升序、无重复；分页由实现方处理。

        回补 35 天会调用很多次，实现方必须走限流。区间内交易所确实没有的分钟（停机）直接缺失，
        不补零。只有币安填 `buy_base` / `sell_base`，其余场所为 None。
        """
        ...


@runtime_checkable
class KlinesHtfSource(Protocol):
    """能提供 1h / 4h / 1d / 1w K 线（ATR、MA55 与 P2 的日 / 周线历史用；只有币安永续实现）。"""

    async def fetch_klines_htf(
        self, market: MarketKind, symbol: str, interval: HtfInterval, limit: int
    ) -> list[BarHtf]:
        """最近 `limit` 根**已收盘**的 K 线，升序。"""
        ...


@runtime_checkable
class OiSource(Protocol):
    """能提供永续未平仓量。"""

    async def fetch_oi(self, symbol: str) -> OiSnap:
        """当前未平仓量，**单边口径**，已换算成币数量与美元（接口给两侧之和的由采集器折半）。"""
        ...


@runtime_checkable
class FundingSource(Protocol):
    """能提供永续资金费率。"""

    async def fetch_funding(self, symbol: str) -> FundingSnap:
        """当前费率（单期）与该合约实际结算间隔。"""
        ...


@runtime_checkable
class PriceSource(Protocol):
    """能提供标记价 / 指数价 / 最新价 / 现货价中的至少一种。"""

    async def fetch_prices(self, symbol: str) -> PriceSnap:
        """该场所能给的价格都填上，给不了的留 None。"""
        ...


@runtime_checkable
class BookSource(Protocol):
    """能提供订单簿快照。"""

    @property
    def book_markets(self) -> frozenset[MarketKind]:
        """支持订单簿的市场。"""
        ...

    async def fetch_book(self, market: MarketKind, symbol: str, depth_pct: float) -> BookSnap:
        """中间价 ±`depth_pct`% 以内的订单簿（档数不够覆盖时如实填 `covered_pct`）。"""
        ...


@runtime_checkable
class TradeStream(Protocol):
    """成交流（WS）：按 1 分钟聚合主动买卖量。"""

    @property
    def venue(self) -> Venue: ...

    @property
    def market(self) -> MarketKind: ...

    def buckets(self, symbol: str) -> AsyncIterator[TradeBucket]:
        """无限异步迭代：每当一分钟走完就产出该分钟的桶（没有成交的分钟也产出，量为 0）。

        断线自动重连（指数退避），**不向外抛网络异常**；断线、序号缺口、乱序越过分钟边界时，
        受影响分钟的桶 `complete=False`。迟到但仍属于未产出分钟的成交照常计入。
        只有迭代被取消（`aclose()` 或任务取消）才结束。
        """
        ...

    def health(self) -> SourceHealth:
        """连接健康：当前是否在线、最近一次收到报文的时刻；`source` 形如 "bybit.ws"。"""
        ...

    async def aclose(self) -> None: ...


@runtime_checkable
class PriceStream(Protocol):
    """实时价流（WS，币安 U 本位行情流）。"""

    @property
    def venue(self) -> Venue: ...

    def ticks(self, symbol: str) -> AsyncIterator[LastPrice]:
        """无限异步迭代最新价；不做节流（每秒最多推一次由运行时负责）。

        断线自动重连且不向外抛网络异常；断线期间不产出，由运行时看 `health()` 决定是否
        退回 REST 轮询（规格第 4 节）。
        """
        ...

    def health(self) -> SourceHealth: ...

    async def aclose(self) -> None: ...


@runtime_checkable
class OptionsCollector(Collector, Protocol):
    """期权链采集（Deribit）。"""

    async def fetch_chain(self, symbol: str) -> OptionChain:
        """全部未到期合约的一次快照（一次汇总请求，不逐合约请求 ticker）。"""
        ...

    async def fetch_dvol(self, symbol: str) -> DvolPoint:
        """最新的 DVOL 指数值。"""
        ...


@runtime_checkable
class HlCollector(Collector, Protocol):
    """Hyperliquid 全市场上下文。"""

    async def fetch_asset_ctx(self, symbol: str) -> HlAssetCtx:
        """该标的永续的上下文；用 `to_oi()` / `to_funding()` / `to_prices()` 换成通用快照。"""
        ...


@runtime_checkable
class MacroCollector(Collector, Protocol):
    """宏观数据（P1 只有稳定币总市值）。"""

    async def fetch_stablecoin_caps(self, days: int) -> list[StablecoinCap]:
        """最近 `days` 天的稳定币总市值日度序列，升序，最后一点是最新值。"""
        ...


class Store(P2Store, Protocol):
    """行情存储（SQLAlchemy + SQLite）。方法都是同步的；运行时需要时自己丢到线程里。

    P2 新增的方法（强平桶、哨兵事件、计算器状态、推送投递记录、DVOL 与痛点历史）声明在
    `market.ports_p2.P2Store`，本协议继承它：实现 `Store` 就要两边的方法都实现。

    通用约定：
    - 时间窗一律左闭右开 `[start_ms, end_ms)`，返回按时间**升序**的 tuple，没有数据返回空 tuple。
    - 写入是幂等的：同一主键（场所 + 市场 + 标的 + 时刻）重复写入以后写的为准，返回实际写入行数。
    - 失败抛 `market.storage.StorageError`。
    """

    # ------------------------------------------------------------ 1m 条与成交流
    def upsert_bars_1m(self, bars: Sequence[Bar1m]) -> int:
        """写入 1m 条（主键 venue + market + symbol + open_ms）。"""
        ...

    def upsert_trade_buckets(self, buckets: Sequence[TradeBucket]) -> int:
        """写入成交流桶（主键同上）；`complete=False` 的也存，但读取时不会并入买卖量。"""
        ...

    def bars_1m(
        self, venue: Venue, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[Bar1m, ...]:
        """`open_ms ∈ [start_ms, end_ms)` 的 1m 条。

        条自身没有买卖量时，用同分钟 `complete=True` 的成交流桶补上 `buy_base` / `sell_base`；
        仍没有则保持 None。
        """
        ...

    def bar_1m_bounds(
        self, venue: Venue, market: MarketKind, symbol: str
    ) -> tuple[int, int] | None:
        """库里该序列最早与最晚一根 1m 条的 `open_ms`；没有数据为 None（回补与覆盖度判断用）。"""
        ...

    def count_bars_1m(
        self, venue: Venue, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> int:
        """窗口内的 1m 条数（判断窗口是否完整，不必把条都读出来）。"""
        ...

    def closes_sampled(
        self,
        venue: Venue,
        market: MarketKind,
        symbol: str,
        start_ms: int,
        end_ms: int,
        step_ms: int,
    ) -> tuple[ClosePoint, ...]:
        """窗口内 `open_ms` 是 `step_ms` 整数倍的 1m 条的收盘价（缺的分钟直接缺失）。"""
        ...

    def flow_hours(
        self, venue: Venue, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[FlowHour, ...]:
        """按整点聚合的主动买卖量（口径同 `bars_1m` 补完后的买卖量）；没有买卖量的小时不返回。"""
        ...

    # ------------------------------------------------------------ 高周期 K 线
    def upsert_bars_htf(self, bars: Sequence[BarHtf]) -> int:
        """写入高周期 K 线（主键 venue + market + symbol + interval + open_ms）。"""
        ...

    def bars_htf(
        self, venue: Venue, market: MarketKind, symbol: str, interval: HtfInterval, limit: int
    ) -> tuple[BarHtf, ...]:
        """最近 `limit` 根，升序。"""
        ...

    # ------------------------------------------------------------ 快照
    def insert_oi(self, snaps: Sequence[OiSnap]) -> int: ...

    def oi_snaps(self, venue: Venue, symbol: str, start_ms: int, end_ms: int) -> tuple[OiSnap, ...]:
        """OI 快照，所有场所、全部历史都已是**单边口径**：读取方不要再乘双边 → 单边的折算系数。"""
        ...

    def insert_funding(self, snaps: Sequence[FundingSnap]) -> int: ...

    def funding_snaps(
        self, venue: Venue, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[FundingSnap, ...]: ...

    def insert_prices(self, snaps: Sequence[PriceSnap]) -> int: ...

    def price_snaps(
        self, venue: Venue, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[PriceSnap, ...]: ...

    def insert_book(self, snap: BookSnap) -> None:
        """写入一份订单簿快照。"""
        ...

    def latest_books(
        self, venue: Venue, market: MarketKind, symbol: str, limit: int
    ) -> tuple[BookSnap, ...]:
        """最近 `limit` 份订单簿，按 `ts_ms` **降序**（第 0 个是最新的，第 1 个是上一轮）。"""
        ...

    # ------------------------------------------------------------ 期权与宏观
    def save_option_chain(self, chain: OptionChain) -> None:
        """写入一份期权链快照。"""
        ...

    def latest_option_chain(self, symbol: str) -> OptionChain | None:
        """最新的一份期权链；没有为 None。"""
        ...

    def insert_dvol(self, point: DvolPoint) -> None: ...

    def latest_dvol(self, symbol: str) -> DvolPoint | None: ...

    def upsert_stablecoin_caps(self, caps: Sequence[StablecoinCap]) -> int: ...

    def stablecoin_caps(self, start_ms: int, end_ms: int) -> tuple[StablecoinCap, ...]: ...

    # ------------------------------------------------------------ 维护
    def prune_before(self, cutoff_ms: int) -> int:
        """删除早于 `cutoff_ms` 的各类行（含强平桶与痛点历史；不含哨兵事件、投递记录与计算器状态），
        返回删除的总行数。"""
        ...

    def close(self) -> None:
        """释放数据库连接。"""
        ...
