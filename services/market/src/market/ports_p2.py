"""P2 新增的端口（地基阶段定稿，**不许改签名**）：强平流、DVOL 历史、以及 `Store` 的 P2 方法。

`market.ports` 再导出这里的名字，并让 `Store` 继承 `P2Store`；约定同 `market.ports`：
采集器只访问公开只读接口、序列按时间升序；Store 的时间窗一律左闭右开 `[start_ms, end_ms)`、
返回 tuple、没有数据返回空 tuple、写入幂等、失败抛 `market.storage.StorageError`。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Protocol, runtime_checkable

from contract import SentinelEvent
from market.domain import DvolPoint, SourceHealth, Venue
from market.domain_p2 import CalcStateRecord, Delivery, ExpiryStat, LiqBucket

__all__ = ["DvolHistorySource", "LiqStream", "P2Store"]


@runtime_checkable
class LiqStream(Protocol):
    """强平流（WS）：按 1 分钟聚合多空强平额（P2；币安与 Bybit 的 U 本位永续）。"""

    @property
    def venue(self) -> Venue: ...

    def buckets(self, symbol: str) -> AsyncIterator[LiqBucket]:
        """无限异步迭代：每当一分钟走完就产出该分钟的桶（没有强平的分钟也产出，金额为 0）。

        约定同 `TradeStream.buckets`：断线自动重连（指数退避），**不向外抛网络异常**；断线与
        订阅后的第一个不完整分钟 `complete=False`；只有迭代被取消才结束。
        该所的流若是抽样 / 限频快照，每个桶的 `lower_bound=True`（口径注明「下限估计」）。
        """
        ...

    def health(self) -> SourceHealth:
        """连接健康；`source` 形如 "binance.liq.ws"。"""
        ...

    async def aclose(self) -> None: ...


@runtime_checkable
class DvolHistorySource(Protocol):
    """能提供 DVOL 指数的历史序列（P2 助推因子 `O_dvol_pct` 的一年分位用）。"""

    async def fetch_dvol_history(self, symbol: str, start_ms: int, end_ms: int) -> list[DvolPoint]:
        """`ts_ms ∈ [start_ms, end_ms)` 的**日度** DVOL 收盘值，升序、无重复；分页由实现方处理。"""
        ...


class P2Store(Protocol):
    """`Store` 的 P2 部分。方法都是同步的；运行时需要时自己丢到线程里。"""

    # ------------------------------------------------------------ 强平桶
    def upsert_liq_buckets(self, buckets: Sequence[LiqBucket]) -> int:
        """写入强平桶（主键 venue + symbol + open_ms；`complete=False` 的也存）。"""
        ...

    def liq_buckets(self, symbol: str, start_ms: int, end_ms: int) -> tuple[LiqBucket, ...]:
        """`open_ms ∈ [start_ms, end_ms)` 的全部场所的强平桶，按 `(open_ms, venue)` 升序。"""
        ...

    # ------------------------------------------------------------ 哨兵事件
    def insert_sentinel_events(self, events: Sequence[SentinelEvent]) -> int:
        """写入事件（`dedup_key + ts_ms` 唯一）。已存在的原样保留、不覆盖；返回**新写入**的条数。"""
        ...

    def sentinel_events(self, start_ms: int, end_ms: int) -> tuple[SentinelEvent, ...]:
        """`ts_ms ∈ [start_ms, end_ms)` 的事件，按 `(ts_ms, id)` 升序（重启后恢复去重状态用）。"""
        ...

    def latest_sentinel_events(self, limit: int) -> tuple[SentinelEvent, ...]:
        """最近 `limit` 条事件，按 `ts_ms` **降序**、同刻按 `id` 升序（即 sentinels 块的顺序）。"""
        ...

    def sentinel_events_by_key(self, dedup_key: str, since_ms: int) -> tuple[SentinelEvent, ...]:
        """某个去重键 `ts_ms ≥ since_ms` 的事件，按 `ts_ms` 升序（去重窗口长于内存窗口时补查）。"""
        ...

    def prune_sentinel_events(self, cutoff_ms: int) -> int:
        """删除早于 `cutoff_ms` 的事件及其投递记录，返回删除的事件条数（保留期见哨兵规则）。"""
        ...

    # ------------------------------------------------------------ 计算器状态
    def save_calc_state(self, record: CalcStateRecord) -> None:
        """保存一个计算器状态（主键 key，后写覆盖先写）。"""
        ...

    def save_calc_states(
        self, records: Sequence[CalcStateRecord], *, replace: bool = False
    ) -> None:
        """一次事务里保存多个计算器状态：要么全写成，要么库里原样不动。

        `replace` 时先删掉原有的全部状态（换上另一套时用）。
        """
        ...

    def load_calc_state(self, key: str) -> CalcStateRecord | None:
        """读取一个计算器状态；没有为 None。键见 `market.calc.states.state_key`。"""
        ...

    def delete_calc_states(self) -> int:
        """删除全部计算器状态（规则版本变了、需要从零重建时用），返回删除的行数。"""
        ...

    # ------------------------------------------------------------ 推送投递记录
    def record_delivery(self, delivery: Delivery) -> None:
        """记录一条事件在一个渠道上的投递结果（主键 event_id + channel，后写覆盖先写）。"""
        ...

    def deliveries_for(self, event_ids: Sequence[str]) -> tuple[Delivery, ...]:
        """这些事件已有的投递记录，按 `(event_id, channel)` 升序；有记录即视为已处理、不再重发。"""
        ...

    # ------------------------------------------------------------ DVOL 与痛点历史
    def upsert_dvol(self, points: Sequence[DvolPoint]) -> int:
        """批量写入 DVOL 点（主键 symbol + ts_ms；历史回补与每轮的最新值共用一张表）。"""
        ...

    def dvol_points(self, symbol: str, start_ms: int, end_ms: int) -> tuple[DvolPoint, ...]:
        """`ts_ms ∈ [start_ms, end_ms)` 的 DVOL 点，升序（一年分位用）。"""
        ...

    def insert_expiry_stats(self, stats: Sequence[ExpiryStat]) -> int:
        """写入一次期权计算的各交割日痛点与持仓（主键 symbol + ts_ms + expiry）。"""
        ...

    def expiry_stats(self, symbol: str, start_ms: int, end_ms: int) -> tuple[ExpiryStat, ...]:
        """`ts_ms ∈ [start_ms, end_ms)` 的记录，按 `(ts_ms, expiry)` 升序。"""
        ...
