"""四所 REST 采集器的可调参数：主机、报价币、分页大小、币安权重折算。

全部带默认值；默认值的依据见同目录 `README_rest.md` 的端点核实表。运行时一般不需要改，
测试与冒烟脚本通过 `dataclasses.replace` 覆盖个别字段（如把分页调小以回放录制的小夹具）。
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["DEFAULT_REST_OPTIONS", "CexRestOptions"]


@dataclass(frozen=True, slots=True)
class CexRestOptions:
    """REST 采集器参数（不可变）。

    Attributes:
        *_url: 各所公开行情主机（不含路径）。
        linear_quote: 线性永续与币安 / Bybit / OKX 现货的报价币；按 1:1 视作美元。
        coinbase_quote: Coinbase 现货的报价币。
        binance_spot_kline_page: 币安现货 K 线每页根数（官方上限 1000，权重恒为 2）。
        binance_perp_kline_page: 币安 U 本位 K 线每页根数（官方上限 1500；≤1000 权重 5，
            >1000 权重 10）。
        binance_depth_limit: 币安现货订单簿每侧档数（官方上限 5000 对应权重 250）。
        binance_default_funding_interval_h: `fundingInfo` 未列出该合约时采用的结算间隔。
        binance_*_weight_per_token: 一个限流令牌折合多少币安权重。限流器按「请求当量 / 秒」计
            （`Settings.limit_for("binance")`），请求消耗 = 权重 ÷ 该值；取值保证
            `rps × 60 × 该值` 不超过官方每分钟权重上限的一半（现货 6000、合约 2400）。
        binance_oi_page: 币安持仓量历史每页点数（官方上限 500）。
        binance_oi_history_ms: 币安持仓量历史只留 30 天，起点更早则整个请求被拒（-1130）；
            这里少取 15 分钟，免得一边翻页一边越界。
        bybit_kline_page: Bybit K 线每页根数（官方上限 1000）。
        bybit_oi_page: Bybit 持仓量历史每页点数（官方上限 200）。
        bybit_retryable_codes: Bybit HTTP 200 但需要稍后重试的业务码
            （10000 = 服务端超时，10006 = 触发频率限制，10016 = 服务内部错误）。
        okx_candle_page: OKX `history-candles` 每页根数（官方上限 100）。
        okx_oi_page: OKX 持仓量历史每页点数（官方上限 100）。
        okx_oi_settle_ms: OKX 持仓量历史的一行在周期结束后多久才算定稿（实测约滞后两分钟）。
        okx_oi_cost: OKX 持仓量历史一次请求消耗的令牌数：该接口限 10 次 / 2 秒，比其它接口严一倍。
        okx_taker_page: OKX 小时主动买卖量每页行数（官方上限 100）。
        okx_taker_settle_ms: OKX 小时主动买卖量在这一小时结束后多久才算定稿（进行中的一行主动买
            恒为 0，刚结束时还会变）。
        okx_taker_cost: OKX 小时主动买卖量一次请求消耗的令牌数：该接口限 5 次 / 2 秒，且持仓服务
            共用同一个出口的额度。
        okx_retryable_codes: OKX HTTP 200 但需要稍后重试的业务码（50011 = 限流）。
        coinbase_candle_page: Coinbase K 线每次请求的最大根数（官方上限 300，超出整个请求被拒）。
        coinbase_book_level: Coinbase 订单簿层级（2 = 按价位聚合的完整订单簿）。
        coinbase_trades_rate_share: 成交逐页回补的限速 = 该场所限速 × 这个比例，用单独的令牌桶，
            主流程的请求不排在它后面；两者合计仍远低于官方的 10 次 / 秒。
        kline_close_grace_ms: K 线收盘后再等多久才取它（毫秒）。收盘只能按本机时钟判断，
            留这点余量覆盖本机时钟偏快与交易所结算延迟；本机时钟误差更大时调大。
    """

    binance_spot_url: str = "https://api.binance.com"
    binance_fapi_url: str = "https://fapi.binance.com"
    binance_dapi_url: str = "https://dapi.binance.com"
    bybit_url: str = "https://api.bybit.com"
    okx_url: str = "https://www.okx.com"
    coinbase_url: str = "https://api.exchange.coinbase.com"
    linear_quote: str = "USDT"
    coinbase_quote: str = "USD"
    binance_spot_kline_page: int = 1000
    binance_perp_kline_page: int = 1000
    binance_depth_limit: int = 5000
    binance_default_funding_interval_h: float = 8.0
    binance_spot_weight_per_token: float = 5.0
    binance_fapi_weight_per_token: float = 2.0
    binance_dapi_weight_per_token: float = 2.0
    binance_oi_page: int = 500
    binance_oi_history_ms: int = 30 * 86_400_000 - 900_000
    bybit_kline_page: int = 1000
    bybit_oi_page: int = 200
    bybit_retryable_codes: tuple[str, ...] = ("10000", "10006", "10016")
    okx_candle_page: int = 100
    okx_oi_page: int = 100
    okx_oi_settle_ms: int = 180_000
    okx_oi_cost: float = 2.0
    okx_taker_page: int = 100
    okx_taker_settle_ms: int = 180_000
    okx_taker_cost: float = 4.0
    okx_retryable_codes: tuple[str, ...] = ("50011",)
    coinbase_candle_page: int = 300
    coinbase_book_level: int = 2
    coinbase_trades_rate_share: float = 0.5
    kline_close_grace_ms: int = 3_000

    def __post_init__(self) -> None:
        positives = {
            "binance_spot_kline_page": self.binance_spot_kline_page,
            "binance_perp_kline_page": self.binance_perp_kline_page,
            "binance_depth_limit": self.binance_depth_limit,
            "binance_default_funding_interval_h": self.binance_default_funding_interval_h,
            "binance_spot_weight_per_token": self.binance_spot_weight_per_token,
            "binance_fapi_weight_per_token": self.binance_fapi_weight_per_token,
            "binance_dapi_weight_per_token": self.binance_dapi_weight_per_token,
            "binance_oi_page": self.binance_oi_page,
            "binance_oi_history_ms": self.binance_oi_history_ms,
            "bybit_kline_page": self.bybit_kline_page,
            "bybit_oi_page": self.bybit_oi_page,
            "okx_candle_page": self.okx_candle_page,
            "okx_oi_page": self.okx_oi_page,
            "okx_oi_cost": self.okx_oi_cost,
            "okx_taker_page": self.okx_taker_page,
            "okx_taker_cost": self.okx_taker_cost,
            "coinbase_candle_page": self.coinbase_candle_page,
            "coinbase_trades_rate_share": self.coinbase_trades_rate_share,
        }
        bad = sorted(name for name, value in positives.items() if value <= 0)
        if bad:
            raise ValueError(f"以下参数必须为正数: {', '.join(bad)}")
        if min(self.kline_close_grace_ms, self.okx_oi_settle_ms, self.okx_taker_settle_ms) < 0:
            raise ValueError("kline_close_grace_ms 与 okx_*_settle_ms 不能为负")


DEFAULT_REST_OPTIONS = CexRestOptions()
