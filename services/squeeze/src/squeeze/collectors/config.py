"""采集器配置：全部来自环境变量（前缀 `SQUEEZE_`），代码里不硬编码限流与窗口参数。

默认值的依据见同目录 README.md 的「端点核实表」。限流默认值都留了余量
（约为官方上限的一半），调高之前先对照官方文档。
"""

from __future__ import annotations

from typing import Final, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

__all__ = ["STAT_PERIOD_MS", "CollectorSettings", "StatPeriod"]

StatPeriod = Literal["5m", "15m", "30m", "1h", "2h", "4h"]

# 统计类端点（多空比、主动买卖量）的周期 → 毫秒。
STAT_PERIOD_MS: Final[dict[str, int]] = {
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "2h": 7_200_000,
    "4h": 14_400_000,
}


class CollectorSettings(BaseSettings):
    """两个交易所采集器共用的配置。"""

    # env_ignore_empty：变量留空等同没设，与 squeeze.config 一致
    model_config = SettingsConfigDict(
        env_prefix="SQUEEZE_", frozen=True, extra="ignore", env_ignore_empty=True
    )

    # ------------------------------------------------------------ HTTP
    http_proxy: str | None = Field(
        default=None, description="出站代理，支持 http:// 与 socks5://；留空则直连"
    )
    http_timeout_s: float = Field(default=10.0, gt=0)
    http_max_retries: int = Field(default=3, ge=0, description="首次请求之外的最大重试次数")
    http_backoff_base_s: float = Field(default=0.5, ge=0)
    http_backoff_max_s: float = Field(default=20.0, ge=0)
    http_backoff_jitter: float = Field(default=0.2, ge=0, le=1)
    http_retry_after_max_s: float = Field(
        default=120.0, ge=0, description="Retry-After 超过该秒数就不再原地等待，直接报限流错误"
    )
    http_health_fail_threshold: int = Field(
        default=3, ge=1, description="同一限流分组连续失败多少次判为数据源不可用"
    )
    http_health_stale_cycles: float = Field(
        default=1.5, gt=0, description="距最近一次成功超过多少个扫描周期判为数据源不可用"
    )
    interval_s: int = Field(
        default=600, gt=0, description="扫描周期（SQUEEZE_INTERVAL_S），只用来换算健康过期时长"
    )
    http_symbol_error_statuses: tuple[int, ...] = Field(
        default=(400, 404),
        description="只跟单个标的有关的 4xx：不计入健康失败；其余 4xx（401/403/451…）计入",
    )
    http_user_agent: str = "squeeze-collector/0.1"

    # ------------------------------------------------------------ 通用
    quote_ccy: str = "USDT"
    sym_multiplier_prefixes: tuple[str, ...] = ("1000000", "1000", "1M")
    deep_concurrency: int = Field(default=8, ge=1, description="同时深扫的标的数")
    error_log_limit: int = Field(default=200, ge=1, description="每轮最多保留的错误条数")
    stat_period: StatPeriod = "1h"
    oi_hist_points: int = Field(default=60, ge=49, le=100, description="1h 粒度 OI 历史点数")
    klines_1d_bars: int = Field(default=40, ge=30, le=299)
    klines_4h_bars: int = Field(
        default=7,
        ge=2,
        le=299,
        description=(
            "已收盘 4h K 线根数：6 根覆盖当日（补 7 日回撤的盘中高点），多 1 根给 4h 涨跌回退"
        ),
    )
    klines_15m_page: int = Field(default=1000, ge=1, le=1500, description="币安 15m K 线每页根数")

    # ------------------------------------------------------------ 币安
    binance_fapi_url: str = "https://fapi.binance.com"
    binance_spot_url: str = "https://api.binance.com"
    binance_max_concurrency: int = Field(default=10, ge=1)
    binance_weight_per_s: float = Field(default=20.0, gt=0, description="/fapi 权重预算（每秒）")
    binance_weight_burst: float = Field(default=60.0, gt=0)
    binance_data_rps: float = Field(default=2.5, gt=0, description="/futures/data 请求预算（每秒）")
    binance_data_burst: float = Field(default=10.0, gt=0)
    binance_spot_weight_per_s: float = Field(default=20.0, gt=0)
    binance_spot_weight_burst: float = Field(default=40.0, gt=0)
    binance_contract_types: tuple[str, ...] = ("PERPETUAL",)
    binance_underlying_types: tuple[str, ...] = ("COIN",)
    binance_default_funding_interval_h: int = Field(
        default=8, ge=1, description="fundingInfo 未列出的合约按该结算间隔处理"
    )

    # ------------------------------------------------------------ OKX
    okx_url: str = "https://www.okx.com"
    okx_max_concurrency: int = Field(default=8, ge=1)
    okx_public_rps: float = Field(default=8.0, gt=0, description="public / market 端点请求预算")
    okx_public_burst: float = Field(default=16.0, gt=0)
    okx_rubik_rps: float = Field(default=4.0, gt=0, description="rubik 统计端点请求预算")
    okx_rubik_burst: float = Field(default=8.0, gt=0)
    okx_inst_categories: tuple[str, ...] = ("1",)
    okx_retryable_codes: tuple[str, ...] = ("50011",)
    okx_candles_page: int = Field(default=100, ge=1, le=300, description="OKX 15m K 线每页根数")

    @field_validator("http_proxy", mode="before")
    @classmethod
    def _blank_proxy_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def health_stale_ms(self) -> int:
        return int(self.http_health_stale_cycles * self.interval_s * 1000)

    @property
    def stat_period_ms(self) -> int:
        return STAT_PERIOD_MS[self.stat_period]
