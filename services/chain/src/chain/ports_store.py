"""存储端口 `ChainStore`（地基阶段定稿，**不许改签名**），覆盖规格 5.4 的全部表。

约定同 market 的 `Store`：
- 方法都是同步的，运行时自己丢到线程里；
- 写入幂等（按各表主键 upsert），一次调用是一个事务，返回写入（或删除）的行数；
- 时间窗一律左闭右开 `[start_ms, end_ms)`；返回 tuple，没有数据返回空 tuple；
- 失败抛 `chain.errors.StorageError`。
按主题拆成几个协议只为控制文件体量，实现方给出一个全部满足的类；哨兵事后表现那一份在
`chain.ports_outcomes`，群体净变化的汇总查询在 `chain.ports_flow`，成交汇总在 `chain.ports_fills`。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol, runtime_checkable

from chain.domain import (
    BigTradeCell,
    BudgetMinute,
    CalcStateRecord,
    CexVenue,
    DataRes,
    Delivery,
    HlAddress,
    HlAggSample,
    HlCohortRow,
    HlFill,
    HlLiqEventRow,
    HlPositionChange,
    HlPositionCur,
    HlProfile,
    HlTrackedTrade,
    LiqOrder,
    MetricPoint,
    MmrTier,
    OiPoint,
    RatioKind,
    RatioPoint,
    TakerPoint,
)
from chain.ports_fills import HlFillHoursStore
from chain.ports_flow import HlFlowStore
from chain.ports_outcomes import OutcomeStore
from contract import SentinelEvent

__all__ = ["CexStore", "ChainStore", "HlStore", "OpsStore"]


class HlStore(Protocol):
    """Hyperliquid 逐户持仓层的表。"""

    # ------------------------------------------------------------ 地址登记
    def upsert_addresses(self, rows: Sequence[HlAddress]) -> int:
        """写入 / 整行覆盖地址登记（主键 address）；内存登记表是权威，不做字段级合并。"""
        ...

    def addresses(self) -> tuple[HlAddress, ...]:
        """全部已知地址，按 address 升序（启动时恢复登记表用）。"""
        ...

    # ------------------------------------------------------------ 仓位
    def upsert_positions(self, rows: Sequence[HlPositionCur]) -> int:
        """写入最新一份仓位与账户摘要（主键 address + symbol）；清零的仓位保留一行。"""
        ...

    def positions(self, symbol: str) -> tuple[HlPositionCur, ...]:
        """该标的的全部最新状态（含已清零的），按 address 升序。"""
        ...

    def insert_position_changes(self, rows: Sequence[HlPositionChange]) -> int:
        """写入仓位变化（主键 ts_ms + address + symbol）。"""
        ...

    def position_changes(
        self, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[HlPositionChange, ...]:
        """窗口内的变化，按 `(ts_ms, address)` 升序。"""
        ...

    def insert_agg_sample(self, sample: HlAggSample) -> None:
        """写入一行汇总（主键 ts_ms + symbol）。"""
        ...

    def agg_samples(self, symbol: str, start_ms: int, end_ms: int) -> tuple[HlAggSample, ...]:
        """窗口内的汇总，按 ts_ms 升序。"""
        ...

    # ------------------------------------------------------------ 成交与画像
    def insert_tracked_trades(self, rows: Sequence[HlTrackedTrade]) -> int:
        """写入被追踪地址的成交（主键 tid + address）。"""
        ...

    def tracked_trades(self, symbol: str, start_ms: int, end_ms: int) -> tuple[HlTrackedTrade, ...]:
        """窗口内的成交，按 `(ts_ms, tid, address)` 升序。"""
        ...

    def upsert_fills(self, rows: Sequence[HlFill]) -> int:
        """写入画像对象的成交明细（主键 address + ts_ms + tid）。

        已经折成汇总的时段不再收明细，不计入返回值。
        """
        ...

    def fills(self, address: str, start_ms: int, end_ms: int) -> tuple[HlFill, ...]:
        """该地址窗口内的成交明细（全部标的），按 `(ts_ms, tid)` 升序；已经折成汇总的不在里面。"""
        ...

    def upsert_profiles(self, rows: Sequence[HlProfile]) -> int:
        """写入画像（主键 address + window_days）。"""
        ...

    def profiles(self, window_days: int | None = None) -> tuple[HlProfile, ...]:
        """全部画像，按 `(address, window_days)` 升序；给了 `window_days` 只取该窗口。"""
        ...

    # ------------------------------------------------------------ 原班地址与强平识别
    def upsert_cohorts(self, rows: Sequence[HlCohortRow]) -> int:
        """写入原班地址登记（主键 band_lo + side + address）。"""
        ...

    def cohorts(self) -> tuple[HlCohortRow, ...]:
        """全部登记，**含已关闭但还在保留期内的**（剩仓比例的分母要算上已离场的地址），
        按 `(band_lo, side, address)` 升序。"""
        ...

    def upsert_hl_liq_events(self, rows: Sequence[HlLiqEventRow]) -> int:
        """写入强平识别记录（主键 ts_ms + address；疑似 → 确认 / 排除时覆盖原行）。"""
        ...

    def hl_liq_events(self, symbol: str, start_ms: int, end_ms: int) -> tuple[HlLiqEventRow, ...]:
        """窗口内**全部状态**的记录，按 `(ts_ms, address)` 升序；对外发布前由调用方筛 confirmed。"""
        ...


class CexStore(Protocol):
    """CEX 估算层的六张表。"""

    def upsert_oi(self, points: Sequence[OiPoint]) -> int:
        """写入 OI 点（主键 venue + symbol + res + ts_ms；单边）。"""
        ...

    def oi_points(
        self, venue: CexVenue, symbol: str, res: DataRes, start_ms: int, end_ms: int
    ) -> tuple[OiPoint, ...]:
        """按 ts_ms 升序。"""
        ...

    def upsert_ratios(self, points: Sequence[RatioPoint]) -> int:
        """写入多空统计点（主键 venue + symbol + kind + period + ts_ms）。"""
        ...

    def ratio_points(
        self,
        venue: CexVenue,
        symbol: str,
        kind: RatioKind,
        period: DataRes,
        start_ms: int,
        end_ms: int,
    ) -> tuple[RatioPoint, ...]:
        """按 ts_ms 升序。"""
        ...

    def upsert_taker(self, points: Sequence[TakerPoint]) -> int:
        """写入主动买卖量（主键 venue + symbol + res + ts_ms）。"""
        ...

    def taker_points(
        self, venue: CexVenue, symbol: str, res: DataRes, start_ms: int, end_ms: int
    ) -> tuple[TakerPoint, ...]:
        """按 ts_ms 升序。"""
        ...

    def insert_liq_orders(self, orders: Sequence[LiqOrder]) -> int:
        """写入强平单（主键是除名义额外的全部列）；返回新写入的条数。"""
        ...

    def liq_orders(self, symbol: str, start_ms: int, end_ms: int) -> tuple[LiqOrder, ...]:
        """全部场所，按 `(ts_ms, venue, side, price, size_base)` 升序。"""
        ...

    def replace_mmr_tiers(self, venue: CexVenue, symbol: str, tiers: Sequence[MmrTier]) -> int:
        """用一份新档位表**整体替换**该所的旧表（同一事务内先删后写）；空序列报错。

        Raises:
            ValueError: `tiers` 为空，或混入了别的场所 / 标的。
        """
        ...

    def mmr_tiers(self, symbol: str) -> tuple[MmrTier, ...]:
        """全部场所的最新档位，按 `(venue, tier)` 升序。"""
        ...

    def upsert_big_trades(self, cells: Sequence[BigTradeCell]) -> int:
        """写入大额成交单元（主键 venue + symbol + open_ms + price_bin + tier；覆盖，不累加）。"""
        ...

    def big_trades(self, symbol: str, start_ms: int, end_ms: int) -> tuple[BigTradeCell, ...]:
        """全部场所，按 `(open_ms, venue, price_bin, tier)` 升序。"""
        ...

    def first_big_trade_ms(self, symbol: str) -> int | None:
        """大额成交采集上线后的第一分钟（全景图的 `since_ms`）；还没有数据为 None。"""
        ...

    def prune_cex(self, cutoff_ms: int) -> int:
        """删除六张 `cex_*` 表里早于 `cutoff_ms` 的行（档位表不删），返回删除的行数。"""
        ...


class OpsStore(Protocol):
    """小时读数、计算器状态、哨兵事件与投递、权重占用、键值。"""

    # ------------------------------------------------------------ 小时读数（规格 5.8，长期保留）
    def insert_metric_points(self, points: Sequence[MetricPoint]) -> int:
        """写入小时读数（主键 metric + symbol + ts_ms）。**已有的不覆盖**，返回新写入的条数。"""
        ...

    def metric_points(
        self, metric: str, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[MetricPoint, ...]:
        """按 ts_ms 升序；`value` 为 None 的行照样返回。"""
        ...

    # ------------------------------------------------------------ 计算器状态
    def save_calc_state(self, record: CalcStateRecord) -> None:
        """保存一个计算器状态（主键 key，后写覆盖先写）。"""
        ...

    def load_calc_state(self, key: str) -> CalcStateRecord | None:
        """读取一个计算器状态；没有为 None。规则版本是否匹配由调用方判断。"""
        ...

    def delete_calc_states(self, prefix: str = "") -> int:
        """删除键以 `prefix` 开头的状态（空串 = 全部），返回删除的行数。"""
        ...

    # ------------------------------------------------------------ 哨兵事件与投递（语义同 market）
    def insert_sentinel_events(self, events: Sequence[SentinelEvent]) -> int:
        """写入事件（`dedup_key + ts_ms` 唯一）。已存在的原样保留、不覆盖；返回**新写入**的条数。"""
        ...

    def sentinel_events(self, start_ms: int, end_ms: int) -> tuple[SentinelEvent, ...]:
        """按 `(ts_ms, id)` 升序。"""
        ...

    def latest_sentinel_events(self, limit: int) -> tuple[SentinelEvent, ...]:
        """最近 `limit` 条，按 `ts_ms` **降序**、同刻按 `id` 升序。"""
        ...

    def sentinel_events_by_key(self, dedup_key: str, since_ms: int) -> tuple[SentinelEvent, ...]:
        """某个去重键 `ts_ms ≥ since_ms` 的事件，按 `ts_ms` 升序。"""
        ...

    def prune_sentinel_events(self, cutoff_ms: int) -> int:
        """删除早于 `cutoff_ms` 的事件及其投递记录，返回删除的事件条数。"""
        ...

    def record_delivery(self, delivery: Delivery) -> None:
        """记录投递结果（主键 event_id + channel，后写覆盖先写）。"""
        ...

    def deliveries_for(self, event_ids: Sequence[str]) -> tuple[Delivery, ...]:
        """这些事件已有的投递记录，按 `(event_id, channel)` 升序。"""
        ...

    # ------------------------------------------------------------ 权重占用
    def upsert_budget_minutes(self, rows: Sequence[BudgetMinute]) -> int:
        """写入每分钟的权重占用（主键 ts_ms）。"""
        ...

    def budget_minutes(self, start_ms: int, end_ms: int) -> tuple[BudgetMinute, ...]:
        """按 ts_ms 升序。"""
        ...

    # ------------------------------------------------------------ 键值与维护
    def get_meta(self, key: str) -> str | None:
        """读 `kv_meta`；没有为 None。"""
        ...

    def set_meta(self, key: str, value: str) -> None:
        """写 `kv_meta`（后写覆盖先写）。不许存密钥。"""
        ...

    def prune(self, cutoffs: Mapping[str, int]) -> Mapping[str, int]:
        """按表清理过期行：表名 → 截止时刻（早于它的删除），返回表名 → 删除行数。

        支持的表名见 `chain.rules.hl_universe.RETENTION_TABLES`；`hl_cohorts` 按 `closed_ms`
        判断（没关闭的不删），其余按 `ts_ms`；`hl_fills` 连同它的汇总一起清，行数只算明细。

        Raises:
            ValueError: 出现不支持的表名。
        """
        ...

    def close(self) -> None:
        """释放连接，可重复调用。"""
        ...


@runtime_checkable
class ChainStore(
    HlStore, HlFlowStore, HlFillHoursStore, CexStore, OpsStore, OutcomeStore, Protocol
):
    """`chain.db` 的完整存储端口；天然满足 `sentinelkit.DeliveryStore`。"""
