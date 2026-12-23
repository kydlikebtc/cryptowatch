"""P2 的表：强平桶、哨兵事件、计算器状态、推送投递记录、各交割日痛点历史。

与 P1 的表共用同一个 `Base`（建引擎时一并建表；老库启动时自动补建，不动已有数据）。
"""

from __future__ import annotations

from sqlalchemy import Index, text
from sqlalchemy.orm import Mapped, mapped_column

from market.storage.models import Base

__all__ = [
    "CalcStateRow",
    "DeliveryRow",
    "ExpiryStatRow",
    "LiqBucketRow",
    "SentinelEventRow",
]


class LiqBucketRow(Base):
    __tablename__ = "liq_buckets"

    venue: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    open_ms: Mapped[int] = mapped_column(primary_key=True)
    long_usd: Mapped[float]
    short_usd: Mapped[float]
    events: Mapped[int]
    complete: Mapped[bool]
    lower_bound: Mapped[bool]


class SentinelEventRow(Base):
    """哨兵事件：`dedup_key + ts_ms` 唯一；整条事件的规范 JSON 放在 `payload`。

    `backfilled`：重建 / 补算期间按历史时刻产生的事件为真——只落库、不推送外部渠道。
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


class CalcStateRow(Base):
    __tablename__ = "calc_states"

    key: Mapped[str] = mapped_column(primary_key=True)
    rule_version: Mapped[str]
    cursor_ms: Mapped[int]
    payload: Mapped[str]
    saved_ms: Mapped[int]


class DeliveryRow(Base):
    __tablename__ = "notify_deliveries"

    event_id: Mapped[str] = mapped_column(primary_key=True)
    channel: Mapped[str] = mapped_column(primary_key=True)
    status: Mapped[str]
    attempts: Mapped[int]
    ts_ms: Mapped[int]
    error: Mapped[str | None]


class ExpiryStatRow(Base):
    __tablename__ = "expiry_stats"

    symbol: Mapped[str] = mapped_column(primary_key=True)
    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    expiry: Mapped[str] = mapped_column(primary_key=True)
    max_pain: Mapped[float | None]
    oi_base: Mapped[float]


Index("ix_liq_buckets_open_ms", LiqBucketRow.open_ms)
Index("ix_sentinel_events_ts_ms", SentinelEventRow.ts_ms)
Index("ix_sentinel_events_id", SentinelEventRow.id)
Index("ix_notify_deliveries_ts_ms", DeliveryRow.ts_ms)
