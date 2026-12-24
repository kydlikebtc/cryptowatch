"""领域类型 · 运行与存储（小时读数、计算器状态、权重占用、冒烟结果）。经 `chain.domain` 再导出。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from contract import CexVenue
from netkit import SourceHealth
from sentinelkit import Delivery

__all__ = [
    "CEX_BIG_SOURCES",
    "CEX_REST_SOURCES",
    "SRC_HL_INFO",
    "SRC_HL_LEADERBOARD",
    "SRC_HL_WS",
    "SRC_MARKET_DB",
    "BudgetMinute",
    "CalcStateRecord",
    "Delivery",
    "MetricPoint",
    "SmokeResult",
    "SourceHealth",
]

# 健康源的名字（`SourceHealth.source`）。与 market 服务的源名不重复，页面上能分清是哪个服务的源。
SRC_HL_INFO: Final = "hyperliquid.info"
SRC_HL_WS: Final = "hyperliquid.ws"
SRC_HL_LEADERBOARD: Final = "hyperliquid.leaderboard"
SRC_MARKET_DB: Final = "market.db"
CEX_REST_SOURCES: Final[Mapping[CexVenue, str]] = MappingProxyType(
    {"binance": "binance.futures_data", "bybit": "bybit.v5", "okx": "okx.v5"}
)
CEX_BIG_SOURCES: Final[Mapping[CexVenue, str]] = MappingProxyType(
    {"binance": "binance.big.ws", "bybit": "bybit.big.ws", "okx": "okx.big.ws"}
)


@dataclass(frozen=True, slots=True)
class MetricPoint:
    """一条小时读数（表 `chain_metric_points`，规格 5.8；主键 metric + symbol + ts_ms）。

    Attributes:
        metric: 名字见规格 5.8 的表，如 "hl.coverage_pct"、"cex.lots_long_btc:binance"。
        ts_ms: UTC 整点。
        value: 当时算不出来为 None——**照样要写这一行**，用来区分「没数据」和「没采集」。
        rule_version: 产出该读数的规则文件版本；取数口径变过的序列另带后缀（见
            `chain.runtime.metrics.LOTS_BASIS`），读的时候按它分段。
    """

    metric: str
    symbol: str
    ts_ms: int
    value: float | None
    rule_version: str


@dataclass(frozen=True, slots=True)
class CalcStateRecord:
    """一个计算器的增量状态（表 `calc_states`，主键 key）。

    Attributes:
        key: 如 "cex.batches:binance"、"liq_est"、"hl.moves"、"sentinel.counters"。
        rule_version: 产出该状态的规则版本；与当前规则不符即丢弃、从零重建。
        cursor_ms: 已经处理到的时刻（不含）。
        payload: `chain.calc.state_codec.dump_state` 的输出。
    """

    key: str
    rule_version: str
    cursor_ms: int
    payload: str
    saved_ms: int


@dataclass(frozen=True, slots=True)
class BudgetMinute:
    """一分钟的权重占用（表 `hl_budget_minutes`，`budget-report` 的依据）。

    Attributes:
        ts_ms: 整分钟。
        used: 该自然分钟内花掉的权重。
        peak_60s: 该分钟内观测到的滚动 60 秒占用的最大值（验收看它不超过 1060）。
        by_category: 各类别的权重；没花过的类别可以缺键。
        n_429: 该分钟收到的 429 次数。
        dropped: 被挤掉（溢出丢弃）的任务数。
    """

    ts_ms: int
    used: int
    peak_60s: int
    by_category: Mapping[str, int]
    n_429: int
    dropped: int


@dataclass(frozen=True, slots=True)
class SmokeResult:
    """一次冒烟检查的结果。

    Attributes:
        name: 接口的短名，如 "hl.clearinghouseState"、"okx.position_tiers"。
        ok: 请求成功且能按预期解析。
        detail: 成功时一句话概括读到什么；失败时是原因（不含密钥、不含完整地址）。
        latency_ms: 耗时；请求没发出去为 None。
    """

    name: str
    ok: bool
    detail: str
    latency_ms: int | None = None
