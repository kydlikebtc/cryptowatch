"""chain 服务的端口（地基阶段定稿，**不许改签名**）：采集能力、权重预算、只读市场库、存储。

采集器的通用约定（同 market）：
- 只访问公开只读接口；失败抛 `netkit.CollectorError` 的子类，不返回半截数据；
- 序列按时间升序、无重复；时间窗一律左闭右开 `[start_ms, end_ms)`，分页由实现方处理；
- 流（返回 `AsyncIterator` 的方法）断线自动重连（指数退避）、**不向外抛网络异常**，
  只有迭代被取消才结束；
- `health()` 不发请求，只报告最近的状况；`aclose()` 可重复调用。
存储端口在 `chain.ports_store`，这里再导出 `ChainStore`。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Protocol, runtime_checkable

from chain.domain import (
    BigTradeCell,
    BudgetUsage,
    CexVenue,
    HlAccountState,
    HlCtx,
    HlFill,
    HlTrade,
    LeaderboardResult,
    LiqMinute,
    LiqOrder,
    MktBar1m,
    MmrTier,
    OiPoint,
    RatioPoint,
    SourceHealth,
    StreamGap,
    TakerPoint,
)
from chain.ports_store import CexStore, ChainStore, HlStore, OpsStore

__all__ = [
    "BigTradeStream",
    "CexCollector",
    "CexStore",
    "ChainStore",
    "HlBudget",
    "HlInfoSource",
    "HlLeaderboardSource",
    "HlStore",
    "HlStream",
    "LiqOrderSource",
    "MarketReader",
    "MmrTierSource",
    "OiHistorySource",
    "OpsStore",
    "RatioSource",
    "TakerVolumeSource",
]


# ---------------------------------------------------------------- Hyperliquid


@runtime_checkable
class HlBudget(Protocol):
    """权重预算的硬闸（规格 5.1）：全部 HL REST 请求共用一个实例。"""

    async def acquire(self, cost: int, category: str) -> None:
        """排队直到拿到 `cost` 点额度；暂停期内一直等到暂停结束。

        成交明细这类「拿到响应才知道附加权重」的请求：发送前按一页的基础权重 acquire，
        收到响应后再 acquire 一次附加权重（同一 `category`），补记的部分同样要排队。

        Args:
            cost: 权重，正整数且不超过桶容量。
            category: `BUDGET_CATEGORIES` 之一，只用于统计与日志，不影响放行顺序
                （谁先谁后由调度器决定）。

        Raises:
            ValueError: `cost` 不在 1..桶容量，或类别不认识。
        """
        ...

    def note_rate_limited(self) -> None:
        """客户端收到 429 时调用：全体暂停，之后一段时间半速（时长在规则文件里）。"""
        ...

    def usage(self) -> BudgetUsage:
        """当前占用，见 `BudgetUsage`。"""
        ...


@runtime_checkable
class HlInfoSource(Protocol):
    """HL 的 info 接口。每次请求（含翻页的每一页）先 `await HlBudget.acquire`；
    `category` 由调用方给，原样传给预算。收到 429 要先调 `note_rate_limited` 再决定重试。"""

    async def fetch_account(self, address: str, *, category: str) -> HlAccountState:
        """一个地址的账户状态（权重 2）。没有任何仓位的地址返回空 `positions`，不算失败。"""
        ...

    async def fetch_fills(
        self, address: str, start_ms: int, end_ms: int, *, category: str
    ) -> list[HlFill]:
        """`ts_ms ∈ [start_ms, end_ms)` 的成交明细，全部标的，按 `(ts_ms, tid)` 升序。

        内部翻页；每页先按 20 记账，拿到响应后按返回条数补记附加权重。
        接口只保留每个地址最近 10,000 条：更早的取不到，**不报错**，调用方按首条时刻判断是否被截断。
        """
        ...

    async def fetch_ctx(self, symbol: str) -> HlCtx:
        """标的上下文（权重 20，类别固定记 `cold`）；只在 WS 断线时兜底。"""
        ...

    def health(self) -> SourceHealth:
        """`source` 为 `SRC_HL_INFO`。"""
        ...

    async def aclose(self) -> None: ...


@runtime_checkable
class HlLeaderboardSource(Protocol):
    """排行榜静态文件（未文档化，约 40 MB）。"""

    async def fetch(self, validator: str | None) -> LeaderboardResult:
        """条件请求；`validator` 是上次的校验值，None 表示强制全量。

        流式解析，峰值内存 ≤ 150 MB；个别行坏了跳过并记日志，坏行过多才算失败。
        """
        ...

    def health(self) -> SourceHealth:
        """`source` 为 `SRC_HL_LEADERBOARD`；`last_ok_ms` 含「未变化」的成功响应。"""
        ...

    async def aclose(self) -> None: ...


@runtime_checkable
class HlStream(Protocol):
    """HL 的 WS 会话；三种订阅可以共用连接。"""

    def trades(self, symbol: str) -> AsyncIterator[HlTrade | StreamGap]:
        """成交流。重连后先产出一个 `StreamGap`，再继续产出成交；按 `tid` 去重。"""
        ...

    def ctx(self, symbol: str) -> AsyncIterator[HlCtx]:
        """标的上下文，约每秒一条。"""
        ...

    def accounts(self, addresses: Sequence[str]) -> AsyncIterator[HlAccountState]:
        """用户级订阅，约每 5 秒一条完整状态。

        Raises:
            ValueError: 超过 10 个地址。
        """
        ...

    def health(self) -> SourceHealth:
        """`source` 为 `SRC_HL_WS`；反映成交流订阅的状况。"""
        ...

    async def aclose(self) -> None: ...


# ---------------------------------------------------------------- CEX


@runtime_checkable
class CexCollector(Protocol):
    """一所的 REST 采集器。能力（下面几个协议）由运行时用 `isinstance` 判断，
    每所只实现自己真实支持的那几个。"""

    @property
    def venue(self) -> CexVenue: ...

    def health(self) -> SourceHealth:
        """`source` 见 `CEX_REST_SOURCES`。"""
        ...

    async def aclose(self) -> None: ...


@runtime_checkable
class OiHistorySource(Protocol):
    """OI 历史（三所都有）。"""

    async def fetch_oi_history(
        self, symbol: str, start_ms: int, end_ms: int, res: str
    ) -> list[OiPoint]:
        """`res` 为 "5m" 或 "1h"。返回值一律是**单边**；最新点有发布滞后，没出现不算失败。
        请求的起点早于对方保留期时从最早可得处开始，不报错。"""
        ...


@runtime_checkable
class RatioSource(Protocol):
    """公开多空统计。"""

    @property
    def ratio_kinds(self) -> frozenset[str]:
        """支持的口径：币安、OKX 三种都有，Bybit 只有 "all_account"。"""
        ...

    async def fetch_ratios(
        self, symbol: str, kind: str, start_ms: int, end_ms: int, period: str
    ) -> list[RatioPoint]:
        """`period` 为 "5m" 或 "1h"；多头占比已换算成 0–1。

        Raises:
            ValueError: `kind` 不在 `ratio_kinds` 里。
        """
        ...


@runtime_checkable
class TakerVolumeSource(Protocol):
    """合约主动买卖量（只有 OKX 实现）。"""

    async def fetch_taker(
        self, symbol: str, start_ms: int, end_ms: int, res: str
    ) -> list[TakerPoint]:
        """`res` 为 "5m" 或 "1h"；进行中的最后一个周期由实现方丢弃。"""
        ...


@runtime_checkable
class LiqOrderSource(Protocol):
    """带价格的强平单（只有 OKX 实现；非全量，约保留 1 天）。"""

    async def fetch_liq_orders(self, symbol: str, since_ms: int) -> list[LiqOrder]:
        """事件时刻 ≥ `since_ms` 的强平单，按 `ts_ms` 升序，已去重。"""
        ...


@runtime_checkable
class MmrTierSource(Protocol):
    """维持保证金档位（Bybit、OKX 实现；币安走规则文件的回退值）。"""

    async def fetch_mmr_tiers(self, symbol: str) -> list[MmrTier]:
        """全部档位，按 `tier` 升序。"""
        ...


@runtime_checkable
class BigTradeStream(Protocol):
    """大额主动成交分档（三所各一个）。"""

    @property
    def venue(self) -> CexVenue: ...

    def cells(self, symbol: str) -> AsyncIterator[BigTradeCell]:
        """每当一分钟走完，产出该分钟的全部非空单元，按 `(price_bin, tier)` 升序。

        先把同一毫秒、同方向的连续成交合并成一笔母单，再按母单名义额定档；母单跨多个价位时
        记到成交均价所在的桶。没有大额成交的分钟不产出任何单元。
        """
        ...

    def health(self) -> SourceHealth:
        """`source` 见 `CEX_BIG_SOURCES`。"""
        ...

    async def aclose(self) -> None: ...


# ---------------------------------------------------------------- 只读市场库


@runtime_checkable
class MarketReader(Protocol):
    """只读市场库（规格 2.5）。同步方法，运行时丢到线程里；**绝不写入**。

    没有配置、版本或列不符时：`health().ok` 为 False，读方法返回空 tuple / None，不抛异常；
    库可用但单次查询失败抛 `chain.errors.MarketDbError`。
    """

    def bars_1m(
        self, venue: str, market: str, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[MktBar1m, ...]:
        """`open_ms ∈ [start_ms, end_ms)` 的 1 分钟条，升序；缺的分钟直接缺失。
        条自身没有买卖量时用同分钟 `complete=1` 的成交流桶补上，仍没有则为 None。"""
        ...

    def liq_minutes(self, symbol: str, start_ms: int, end_ms: int) -> tuple[LiqMinute, ...]:
        """全部场所的强平桶，按 `(open_ms, venue)` 升序。"""
        ...

    def latest_bar_ms(self, venue: str, market: str, symbol: str) -> int | None:
        """该序列最新一根 1 分钟条的开盘时刻；没有为 None。"""
        ...

    def health(self) -> SourceHealth:
        """`source` 为 `SRC_MARKET_DB`；最新一根币安永续 1 分钟条超过 180 秒即 `ok=False`。"""
        ...

    def close(self) -> None:
        """关闭连接，可重复调用。"""
        ...
