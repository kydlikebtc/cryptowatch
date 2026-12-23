"""领域类型 · CEX 估算层与只读市场库（规格第 4.1 节）。经 `chain.domain` 再导出。

单位约定同 `chain.domain_hl`。**CEX 的 OI 一律是单边**（规格 3.2）：币安、OKX 的接口值乘以规则
文件里的 `oi_side_factor`，Bybit 取单边字段。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from contract import CexVenue, PositionSide, RatioKind

__all__ = [
    "BigTradeCell",
    "DataRes",
    "LiqMinute",
    "LiqOrder",
    "LiqPriceKind",
    "MarketKind",
    "MktBar1m",
    "MmrTier",
    "OiPoint",
    "RatioPoint",
    "TakerPoint",
    "TradeTier",
]

MarketKind = Literal["spot", "perp", "mark"]
"""只读市场库里的行情种类；`mark` 是标记价条（没有成交量）。"""
DataRes = Literal["5m", "1h"]
"""历史统计的粒度。"""
TradeTier = Literal[1, 2, 3]
"""大额成交的档位：门槛在 `panorama_v1.json` 的 `big.tiers_usd`，取满足的最高一档。"""
LiqPriceKind = Literal["bankruptcy", "fill_avg"]


@dataclass(frozen=True, slots=True)
class MktBar1m:
    """只读市场库的一根 1 分钟条（已收盘）。

    Attributes:
        venue: 场所标识，与 market 相同（"binance"、"bybit"、"okx"、"coinbase"…）。
        vol_base: 成交量；标记价条为 0。
        buy_base, sell_base: 主动买 / 卖量。条自身没有时用同分钟完整的成交流桶补上，
            仍没有为 None（两个要么都有、要么都没有）。
    """

    venue: str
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
        """主动净量（买 − 卖）；没有买卖量为 None。"""
        if self.buy_base is None or self.sell_base is None:
            return None
        return self.buy_base - self.sell_base

    @property
    def typical(self) -> float:
        """典型价 (高 + 低 + 收) ÷ 3。"""
        return (self.high + self.low + self.close) / 3


@dataclass(frozen=True, slots=True)
class LiqMinute:
    """只读市场库的一个 1 分钟强平桶（按场所）。

    Attributes:
        long_usd, short_usd: 多头 / 空头被强平额；没有强平的分钟为 0。
        complete: 这一分钟流没有断过；为 False 时金额只能当下限。
        lower_bound: 该所的流是抽样的（币安），金额恒为下限。
    """

    venue: CexVenue
    symbol: str
    open_ms: int
    long_usd: float
    short_usd: float
    complete: bool
    lower_bound: bool


@dataclass(frozen=True, slots=True)
class OiPoint:
    """一个 OI 历史点（表 `cex_oi`，主键 venue + symbol + res + ts_ms）。

    Attributes:
        ts_ms: 该点代表的时刻（周期边界，按 `res` 对齐 UTC）。
        oi_base: OI，**单边**。
        oi_usd: 折美元，单边；接口不给时用币数量 × 当时价格折算。
        res: 数据粒度。OKX 的 5 分钟历史只有约 5 天，更早用 1 小时点。
    """

    venue: CexVenue
    symbol: str
    ts_ms: int
    oi_base: float
    oi_usd: float
    res: DataRes


@dataclass(frozen=True, slots=True)
class RatioPoint:
    """一个多空统计点（表 `cex_ratios`）。

    Attributes:
        long_share: 多头占比，0–1。接口只给「多 ÷ 空」r 时由采集器换算成 r ÷ (1 + r)。
    """

    venue: CexVenue
    symbol: str
    kind: RatioKind
    ts_ms: int
    period: DataRes
    long_share: float


@dataclass(frozen=True, slots=True)
class TakerPoint:
    """一个周期的合约主动买卖量（表 `cex_taker`；只有 OKX）。`ts_ms` 是周期起点。"""

    venue: CexVenue
    symbol: str
    ts_ms: int
    res: DataRes
    buy_base: float
    sell_base: float


@dataclass(frozen=True, slots=True)
class LiqOrder:
    """一笔带价格的强平单（表 `cex_liq_orders`；只有 OKX，非全量）。

    Attributes:
        ts_ms: 强平发生的时刻，不是收到的时刻。
        side: 被强平的方向。
        price_kind: bankruptcy 破产价；fill_avg 成交均价。
    """

    venue: CexVenue
    symbol: str
    ts_ms: int
    side: PositionSide
    size_base: float
    price: float
    price_kind: LiqPriceKind


@dataclass(frozen=True, slots=True)
class MmrTier:
    """一个维持保证金档位（表 `cex_mmr_tiers`，只留最新一份）。

    Attributes:
        tier: 档位序号，从 1 开始；清算估算只用第 1 档。
        notional_cap_usd: 该档名义额上限；接口按张 / 币给上限时按当时价格折算。
        mmr: 维持保证金率，小数（0.004 = 0.4%）。
        source: api 来自公开接口；manual 来自规则文件的回退值。
    """

    venue: CexVenue
    symbol: str
    tier: int
    notional_cap_usd: float
    mmr: float
    max_leverage: float
    as_of_ms: int
    source: Literal["api", "manual"]


@dataclass(frozen=True, slots=True)
class BigTradeCell:
    """一分钟 × 价格桶 × 档位的大额主动成交累计（表 `cex_big_trades`）。

    Attributes:
        open_ms: 整分钟。
        price_bin: 价格桶下沿，桶宽 = `panorama_v1.json` 的 `big.store_bin_usd`。
        tier: 母单名义额达到的**最高**一档，三档互斥（一笔母单只进一格）。
        buy_base, sell_base: 主动买 / 主动卖数量。
        n: 母单笔数。
    """

    venue: CexVenue
    symbol: str
    open_ms: int
    price_bin: float
    tier: TradeTier
    buy_base: float
    sell_base: float
    n: int
