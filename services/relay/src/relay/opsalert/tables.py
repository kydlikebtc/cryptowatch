"""运维告警自己的三张表。与登录库同一个文件，用独立的 metadata：不改既有表，启动时建。"""

from __future__ import annotations

from sqlalchemy import BigInteger, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

__all__ = ["AlertRow", "DeliveryRow", "MarkRow", "OpsBase"]


class OpsBase(DeclarativeBase):
    pass


class AlertRow(OpsBase):
    """一件事从越线到恢复占一行；要被查询的才单独成列，其余在 `detail_json`。"""

    __tablename__ = "ops_alerts"

    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    opened_ms: Mapped[int] = mapped_column(BigInteger, primary_key=True, index=True)
    rule_id: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    last_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    resolved_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    detail_json: Mapped[str] = mapped_column(Text, nullable=False)


class DeliveryRow(OpsBase):
    """每条消息在每个渠道的投递结果。"""

    __tablename__ = "ops_deliveries"

    event_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    channel: Mapped[str] = mapped_column(String(16), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    ts_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class MarkRow(OpsBase):
    """只写一次的时刻，如第一次启用运维告警。"""

    __tablename__ = "ops_marks"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
