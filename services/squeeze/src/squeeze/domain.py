"""采集器（collectors）与引擎（scoring / signals）之间的边界类型。

本文件在地基阶段定稿，采集器实现方与引擎实现方都依赖它，**不许改签名**。

通用约定：
- 所有类型不可变（frozen dataclass，序列一律 tuple）。
- 时间一律 UTC Unix 毫秒（`*_ms`）。
- `*_pct` 是百分数：1.5 表示 1.5%，不是 0.015。
- `*_usd` 是美元名义金额（USDT 计价按 1:1 视作美元），**不是**百万美元；
  换算成契约里的 `*_m`（百万美元）由引擎负责。
- 可空字段为 None 表示「交易所没给 / 拉取失败」，引擎对缺失输入的因子记 0 分。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from contract import Exchange

# SourceHealth 的定义已上移到共享包（market 服务共用同一类型），这里原样再导出。
from netkit.health import SourceHealth

__all__ = [
    "DeepRow",
    "Exchange",
    "ExchangeCollector",
    "Kline",
    "MarketRow",
    "OiPoint",
    "ScanLoad",
    "SourceHealth",
]


@dataclass(frozen=True, slots=True)
class MarketRow:
    """粗筛：全市场一行一个 USDT 本位永续合约。

    Attributes:
        exchange: 交易所，"binance" 或 "okx"。
        sym: base 币种代号，大写，两所口径一致（如 "BTC"），用于双所合并。
        inst_id: 交易所原生合约标识（币安 "BTCUSDT"，OKX "BTC-USDT-SWAP"）。
        price: 最新成交价，USDT。
        chg_24h_pct: 24 小时涨跌幅，百分数（滚动 24h，以交易所 ticker 口径为准）。
        vol_24h_usd: 24 小时成交额，美元（报价币成交额，不是张数或币数）。
        funding_pct: 当前 / 预测的单期资金费率，百分数（-0.05 表示 -0.05%）；未知为 None。
        mark_price: 标记价格，USDT；未知为 None。
        index_price: 指数价格，USDT；未知为 None。
            基差由引擎计算：`(mark_price / index_price - 1) * 100`。
    """

    exchange: Exchange
    sym: str
    inst_id: str
    price: float
    chg_24h_pct: float
    vol_24h_usd: float
    funding_pct: float | None = None
    mark_price: float | None = None
    index_price: float | None = None


@dataclass(frozen=True, slots=True)
class OiPoint:
    """持仓量历史的一个采样点（1 小时粒度）。

    Attributes:
        ts_ms: 采样时刻，UTC 毫秒。
        oi_usd: 该时刻持仓量的美元名义价值。
    """

    ts_ms: int
    oi_usd: float


@dataclass(frozen=True, slots=True)
class Kline:
    """一根**已收盘**的 K 线（采集器不返回进行中的 K 线）。价格单位 USDT。

    Attributes:
        open_ms: 开盘时刻，UTC 毫秒（K 线周期的起点）。
        open: 开盘价。
        high: 最高价。
        low: 最低价。
        close: 收盘价。
        vol_usd: 该周期成交额，美元（报价币成交额）；交易所不提供时为 None。
    """

    open_ms: int
    open: float
    high: float
    low: float
    close: float
    vol_usd: float | None = None


@dataclass(frozen=True, slots=True)
class DeepRow:
    """深扫：粗筛入围标的的明细，一行一个合约。

    Attributes:
        exchange: 交易所。
        inst_id: 交易所原生合约标识，与 `MarketRow.inst_id` 对应。
        oi_usd: 当前持仓量美元名义价值；未知为 None。
        oi_hist: 持仓量历史，1 小时粒度，按 `ts_ms` 升序，至少覆盖最近 48 小时
            （≥ 49 个点时可直接算 24h / 48h 变化）；拉取失败为空元组。
        fr_int_h: 资金费率结算间隔，小时（1 / 4 / 8）；未知为 None。
        top_ls: 大户（头部账户）多空持仓人数比，比值（1.5 表示多:空 = 1.5:1）；未知为 None。
        glb_ls: 全体账户多空人数比，比值；未知为 None。
        taker_bs: 主动买入 ÷ 主动卖出成交量比，比值；未知为 None。
        klines_1d: 日线，按 `open_ms` 升序，**只含已收盘**，至少 30 根；拉取失败为空元组。
        klines_4h: 4 小时线，按 `open_ms` 升序，**只含已收盘**，至少 2 根
            （最后一根是最近一根已收盘的 4h K 线）；拉取失败为空元组。
    """

    exchange: Exchange
    inst_id: str
    oi_usd: float | None = None
    oi_hist: tuple[OiPoint, ...] = ()
    fr_int_h: int | None = None
    top_ls: float | None = None
    glb_ls: float | None = None
    taker_bs: float | None = None
    klines_1d: tuple[Kline, ...] = ()
    klines_4h: tuple[Kline, ...] = ()


@dataclass(frozen=True, slots=True)
class ScanLoad:
    """一轮扫描在一个限流分组上的开销，用来在启动时估算最短耗时。

    采集器可以提供协议之外的 `scan_loads(symbols) -> tuple[ScanLoad, ...]`。

    Attributes:
        group: 限流分组名。
        cost: 一轮要花掉的令牌数（请求数或权重）。
        rate_per_s: 令牌每秒补充多少。
        burst: 桶容量，即开始时现成的令牌数。
    """

    group: str
    cost: float
    rate_per_s: float
    burst: float

    @property
    def min_s(self) -> float:
        """只算限流等待的理论最短秒数；网络耗时、重试都另算。"""
        return max(0.0, (self.cost - self.burst) / self.rate_per_s)


@runtime_checkable
class ExchangeCollector(Protocol):
    """交易所采集器协议。

    实现约定：
    - 网络层错误在实现内部重试；整体失败才抛异常，单个标的失败不抛（跳过并记日志）。
    - 不做评分、不碰数据库；返回值都是本模块的不可变类型。

    Attributes:
        name: 交易所名，取值同 `Exchange`（"binance" / "okx"）。
    """

    name: str

    async def fetch_universe(self) -> list[MarketRow]:
        """全部在交易中的 USDT 本位永续合约，一行一个。"""
        ...

    async def fetch_spot_bases(self) -> frozenset[str]:
        """该所有 USDT 现货交易对的 base 币种集合（大写，口径同 `MarketRow.sym`）。"""
        ...

    async def fetch_deep(self, inst_ids: Sequence[str]) -> list[DeepRow]:
        """拉取给定合约的深扫数据。

        返回顺序不保证与入参一致；单个合约失败时省略该行（或返回字段为 None / 空的行），
        不影响其余合约。
        """
        ...

    async def fetch_klines_15m(self, inst_id: str, start_ms: int, end_ms: int) -> list[Kline]:
        """归因用 15 分钟 K 线。

        返回 `start_ms <= open_ms < end_ms` 且**已收盘**的 K 线，按 `open_ms` 升序、无重复。
        """
        ...

    def health(self) -> SourceHealth:
        """该采集器最近一轮的数据源健康状态（纯读取，不发请求）。"""
        ...
