"""`chain.db` 的表定义 · 小时读数、计算器状态、哨兵事件与投递、键值（规格 5.4、5.8）。"""

from __future__ import annotations

from sqlalchemy import Index, text
from sqlalchemy.orm import Mapped, mapped_column

from chain.storage.models import NARROW, Base
from chain.storage.packed import PackedText

__all__ = [
    "CalcStateRow",
    "ChainMetricPointRow",
    "KvMetaRow",
    "NotifyDeliveryRow",
    "SentinelEventRow",
]


class ChainMetricPointRow(Base):
    """小时读数（规格 5.8）：只增不改、长期保留；`value` 为 NULL 表示当时算不出来。"""

    __tablename__ = "chain_metric_points"
    __table_args__ = NARROW

    metric: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    value: Mapped[float | None]
    rule_version: Mapped[str]


class CalcStateRow(Base):
    """计算器的增量状态；`payload` 可能有几百 KB，所以保留 rowid，大的压缩后存。"""

    __tablename__ = "calc_states"

    key: Mapped[str] = mapped_column(primary_key=True)
    rule_version: Mapped[str]
    cursor_ms: Mapped[int]
    payload: Mapped[str] = mapped_column(PackedText)
    saved_ms: Mapped[int]


class SentinelEventRow(Base):
    """哨兵事件，结构与 `market.db` 的同名表相同；整条事件的规范 JSON 在 `payload`。

    `backfilled` 在 `market` 里标记补算期产生的事件。本服务的端口没有这个动作，恒为 0；
    保留这一列是为了两边的事件表能用同一套读法。
    """

    __tablename__ = "sentinel_events"

    dedup_key: Mapped[str] = mapped_column(primary_key=True)
    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    id: Mapped[str]
    rule_id: Mapped[str]
    cat: Mapped[str]
    severity: Mapped[str]
    payload: Mapped[str]
    backfilled: Mapped[bool] = mapped_column(default=False, server_default=text("0"))


class NotifyDeliveryRow(Base):
    """推送投递记录。"""

    __tablename__ = "notify_deliveries"

    event_id: Mapped[str] = mapped_column(primary_key=True)
    channel: Mapped[str] = mapped_column(primary_key=True)
    status: Mapped[str]
    attempts: Mapped[int]
    ts_ms: Mapped[int]
    error: Mapped[str | None]


class KvMetaRow(Base):
    """零散的键值，如排行榜条件请求的校验值。不许存密钥。"""

    __tablename__ = "kv_meta"

    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[str]


Index("ix_sentinel_events_ts_ms", SentinelEventRow.ts_ms)
Index("ix_sentinel_events_id", SentinelEventRow.id)
