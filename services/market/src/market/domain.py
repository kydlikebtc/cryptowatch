"""领域类型：采集器、存储、计算器之间传递的全部数据结构。

本文件在地基阶段定稿，采集器 / 存储 / 计算器 / 运行时的实现方都依赖它，**不许改签名**。

通用约定：
- 所有类型不可变（frozen dataclass，序列一律 tuple）。
- 标的参数化：`symbol` 是 base 币种代号（大写，如 "BTC"），不是交易所合约名；
  合约名的拼装（"BTCUSDT"、"BTC-USDT-SWAP"、"BTC-USD"…）是各采集器内部的事。
- 时间一律 UTC Unix 毫秒（`*_ms`）。
- `*_base` 是标的币数量（BTC 个数）；张数 / 币本位面值由采集器换算好。
- `*_usd` 是美元金额（USDT / USDC 按 1:1 视作美元），**不是**百万美元。
- `*_pct` 是百分数：0.01 表示 0.01%。
- 价格单位美元。
- 可空字段为 None 表示「该场所不提供 / 本次没取到」，计算器遇到缺失输入输出 null，不许补 0。
- 序列的排序约定写在各使用处（ports / calc）：默认按时间升序。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Literal

from contract import OiVenue
from netkit import SourceHealth

__all__ = [
    "HOURS_8",
    "OI_BOTH_SIDES",
    "OI_VENUE_NAMES",
    "Bar1m",
    "BarHtf",
    "BookLevel",
    "BookSnap",
    "ClosePoint",
    "DvolPoint",
    "FlowHour",
    "FundingSnap",
    "HlAssetCtx",
    "HtfInterval",
    "LastPrice",
    "MarketKind",
    "OiSnap",
    "OptionChain",
    "OptionKind",
    "OptionQuote",
    "PriceSnap",
    "SourceHealth",
    "StablecoinCap",
    "TradeBucket",
    "Venue",
]

Venue = Literal[
    "binance", "binance_coinm", "bybit", "okx", "coinbase", "hyperliquid", "deribit"
]  # fmt: skip
"""场所。"binance" 的永续指 U 本位；币本位单列为 "binance_coinm"（只采 OI）。"""

MarketKind = Literal["spot", "perp", "mark"]
"""市场种类。"mark" 是永续**标记价**的 K 线序列（只有 OHLC，成交量恒为 0、没有买卖量），
只用于基差的历史统计——与基差当前值（标记价 ÷ 现货价）同口径；订单簿、成交流、高周期 K 线不用它。"""
HtfInterval = Literal["1h", "4h", "1d", "1w"]
OptionKind = Literal["call", "put"]

HOURS_8: Final = 8.0

OI_BOTH_SIDES: Final = 2.0
"""双边未平仓量 ÷ 它 = 单边未平仓量：每张未平仓合约恰有一个多头和一个空头，把两侧相加就数了两遍。"""

OI_VENUE_NAMES: Final[Mapping[Venue, OiVenue]] = MappingProxyType(
    {
        "binance": "binance_usdm",
        "bybit": "bybit",
        "okx": "okx",
        "binance_coinm": "binance_coinm",
        "hyperliquid": "hyperliquid",
    }
)
"""领域场所 → 契约 `OiRow.venue` 的名字。"""


@dataclass(frozen=True, slots=True)
class Bar1m:
    """一根**已收盘**的 1 分钟聚合条。

    Attributes:
        venue / market / symbol: 场所、现货或永续、标的。
        open_ms: 开盘时刻（整分钟）；该条覆盖 `[open_ms, open_ms + 60_000)`。
        open / high / low / close: 美元。
        vol_base: 成交量，标的币数量。
        buy_base: 主动买入量（taker buy），标的币数量。币安 K 线自带；其余场所 REST 不提供，
            为 None——`Store.bars_1m` 读出时会用同分钟的完整成交流桶补上，仍没有则保持 None。
        sell_base: 主动卖出量；与 `buy_base` 同时为 None 或同时有值。
    """

    venue: Venue
    market: MarketKind
    symbol: str
    open_ms: int
    open: float
    high: float
    low: float
    close: float
    vol_base: float
    buy_base: float | None = None
    sell_base: float | None = None

    @property
    def net_base(self) -> float | None:
        """主动净买入 = buy_base − sell_base；缺买卖量时为 None。"""
        if self.buy_base is None or self.sell_base is None:
            return None
        return self.buy_base - self.sell_base


@dataclass(frozen=True, slots=True)
class BarHtf:
    """一根**已收盘**的高周期 K 线（1h / 4h / 1d / 1w），ATR、MA55 与 P2 的日 / 周线历史用。

    Attributes:
        interval: "1h" | "4h" | "1d" | "1w"；日线按 UTC 00:00 切分，周线自周一 00:00 UTC 起。
        open_ms: 开盘时刻。
        vol_base: 成交量，标的币数量。
    """

    venue: Venue
    market: MarketKind
    symbol: str
    interval: HtfInterval
    open_ms: int
    open: float
    high: float
    low: float
    close: float
    vol_base: float


@dataclass(frozen=True, slots=True)
class ClosePoint:
    """按固定步长抽样的收盘价（基差 30 日统计用）：`ts_ms` 是该 1m 条的开盘时刻。"""

    ts_ms: int
    price: float


@dataclass(frozen=True, slots=True)
class FlowHour:
    """一小时的主动买卖量聚合（现货 7 / 30 日基线用）。

    Attributes:
        open_ms: 整点时刻；覆盖 `[open_ms, open_ms + 3_600_000)`。
        buy_base / sell_base: 该小时内有买卖量的 1m 条之和。
        minutes: 该小时内**有买卖量**的 1m 条数（0-60）；不足 60 说明该小时数据不完整，
            计算器按规则里的完整度门槛决定是否采用。
    """

    open_ms: int
    buy_base: float
    sell_base: float
    minutes: int


@dataclass(frozen=True, slots=True)
class OiSnap:
    """永续未平仓量快照，**一律单边口径**（一张合约只算一次，不是多空两侧之和）。

    各所接口的口径不同，由采集器在产出快照之前折好：币安、OKX 的接口值就是单边；Bybit 取单边字段；
    Hyperliquid 的接口值是两侧之和，由 `HlAssetCtx.to_oi` 折成单边。只有口径一致，全所合计才成立。

    Attributes:
        ts_ms: 交易所给的数据时刻；没有则为取数时刻。
        oi_base: 单边未平仓量，标的币数量（张数 × 面值、币本位美元面值 ÷ 价格都已换算）。
        oi_usd: 单边未平仓量，美元。
    """

    venue: Venue
    symbol: str
    ts_ms: int
    oi_base: float
    oi_usd: float


@dataclass(frozen=True, slots=True)
class FundingSnap:
    """永续资金费率快照。

    Attributes:
        rate_pct: **单期**费率，百分数（当前预测 / 最新一期，以各所「当前费率」口径为准）。
        interval_h: 该合约实际结算间隔，小时（币安 / Bybit / OKX 多为 8，也可能 4；HL 为 1）。
        next_funding_ms: 下次结算时刻；场所不提供为 None。
    """

    venue: Venue
    symbol: str
    ts_ms: int
    rate_pct: float
    interval_h: float
    next_funding_ms: int | None = None

    @property
    def rate_8h_pct(self) -> float:
        """折成 8 小时等效的费率，百分数。"""
        return self.rate_pct * HOURS_8 / self.interval_h


@dataclass(frozen=True, slots=True)
class PriceSnap:
    """一个场所的价格快照；四个价格都可空（该场所没有这个品种 / 这次没取到）。

    Attributes:
        mark_price: 永续标记价。
        index_price: 永续指数价（HL 为 oracle 价）。
        last_price: 永续最新成交价。
        spot_price: 本所现货最新成交价（Coinbase 只有这一项）。
    """

    venue: Venue
    symbol: str
    ts_ms: int
    mark_price: float | None = None
    index_price: float | None = None
    last_price: float | None = None
    spot_price: float | None = None


@dataclass(frozen=True, slots=True)
class LastPrice:
    """实时价通道的一笔最新价（WS 行情流；断线时由 REST 轮询兜底产生）。"""

    venue: Venue
    symbol: str
    price: float
    ts_ms: int


@dataclass(frozen=True, slots=True)
class BookLevel:
    """订单簿一档。"""

    price: float
    qty_base: float


@dataclass(frozen=True, slots=True)
class BookSnap:
    """订单簿快照，只保留中间价 ±`depth_pct`% 以内的档位。

    Attributes:
        bids: 买盘，按价格**降序**（最优买价在前）。
        asks: 卖盘，按价格**升序**（最优卖价在前）。
        depth_pct: 采集时截取的深度范围，百分数（规格为 3）。交易所单次返回的档数不足以
            覆盖该范围时，实际范围更窄——`covered_pct` 给出真实覆盖到的最小一侧。
        covered_pct: 实际覆盖范围（两侧取小），百分数。
    """

    venue: Venue
    market: MarketKind
    symbol: str
    ts_ms: int
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]
    depth_pct: float
    covered_pct: float


@dataclass(frozen=True, slots=True)
class TradeBucket:
    """成交流按 1 分钟聚合的主动买卖量。

    Attributes:
        open_ms: 整分钟；覆盖 `[open_ms, open_ms + 60_000)`，按成交时间归桶。
        buy_base / sell_base: taker 为买方 / 卖方的成交量，标的币数量。
        trades: 成交笔数。
        complete: 这一分钟内连接始终在线且序号无缺口为 True；断线 / 缺口 / 订阅后的第一个
            不完整分钟为 False。只有 complete 的桶才会被并入 `Bar1m` 的买卖量。
    """

    venue: Venue
    market: MarketKind
    symbol: str
    open_ms: int
    buy_base: float
    sell_base: float
    trades: int
    complete: bool


@dataclass(frozen=True, slots=True)
class OptionQuote:
    """期权链里的一个合约。

    Attributes:
        instrument: 交易所合约名，如 "BTC-25DEC26-100000-C"。
        expiry_ms: 交割时刻（Deribit 为交割日 08:00 UTC）。
        strike: 行权价，美元。
        kind: "call" | "put"。
        oi_contracts: 未平仓量，合约张数。
        contract_size: 合约乘数：每张对应多少个标的币（Deribit BTC 期权为 1）。
            以币计的 OI = oi_contracts × contract_size。
        mark_iv: 标记隐含波动率，年化**百分数**（55.2 表示 55.2%）；交易所没给为 None。
        underlying_price: 该合约对应的标的远期 / 期货价，美元（Black-76 的 F）；没给为 None。
    """

    instrument: str
    expiry_ms: int
    strike: float
    kind: OptionKind
    oi_contracts: float
    contract_size: float
    mark_iv: float | None
    underlying_price: float | None

    @property
    def oi_base(self) -> float:
        """未平仓量，标的币数量。"""
        return self.oi_contracts * self.contract_size


@dataclass(frozen=True, slots=True)
class OptionChain:
    """一次期权链快照。

    Attributes:
        ts_ms: 取数时刻。
        index_price: 标的指数价，美元（预期波动、GEX 的 S）。
        quotes: 全部未到期合约，按 (expiry_ms, strike, kind) 升序。
    """

    venue: Venue
    symbol: str
    ts_ms: int
    index_price: float
    quotes: tuple[OptionQuote, ...]


@dataclass(frozen=True, slots=True)
class DvolPoint:
    """Deribit DVOL 指数的一个点；`value` 是年化波动率百分数。"""

    symbol: str
    ts_ms: int
    value: float


@dataclass(frozen=True, slots=True)
class HlAssetCtx:
    """Hyperliquid 全市场上下文里一个永续的条目（保留接口原值，不做口径换算）。

    Attributes:
        funding_rate_pct: 当前**每小时**费率，百分数。
        oi_base: 接口原值，标的币数量，是**多空两侧之和（双边）**；`to_oi()` 换出的 `OiSnap` 才是
            单边。不要拿它直接与别的场所相加或比较。
        mark_price / oracle_price: 标记价 / 预言机价，美元。
        mid_price: 盘口中间价；没有为 None。
        day_volume_usd: 近 24h 成交额，美元；没有为 None。
    """

    symbol: str
    ts_ms: int
    mark_price: float
    oracle_price: float
    oi_base: float
    funding_rate_pct: float
    mid_price: float | None = None
    day_volume_usd: float | None = None

    def to_oi(self) -> OiSnap:
        """换成通用的 OI 快照：双边原值 ÷ 2 折成单边，美元按标记价折算。"""
        single = self.oi_base / OI_BOTH_SIDES
        return OiSnap("hyperliquid", self.symbol, self.ts_ms, single, single * self.mark_price)

    def to_funding(self) -> FundingSnap:
        """换成通用的费率快照（结算间隔 1 小时）。"""
        return FundingSnap("hyperliquid", self.symbol, self.ts_ms, self.funding_rate_pct, 1.0)

    def to_prices(self) -> PriceSnap:
        """换成通用的价格快照（oracle 价记为 index_price，中间价记为 last_price）。"""
        return PriceSnap(
            venue="hyperliquid",
            symbol=self.symbol,
            ts_ms=self.ts_ms,
            mark_price=self.mark_price,
            index_price=self.oracle_price,
            last_price=self.mid_price,
        )


@dataclass(frozen=True, slots=True)
class StablecoinCap:
    """稳定币总市值的一个日度点。

    Attributes:
        ts_ms: 数据源给的日期时刻（UTC 00:00）。
        total_usd: 全部稳定币流通市值合计，美元。
    """

    ts_ms: int
    total_usd: float
