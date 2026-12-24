"""`chain.db` 的表定义 · 哨兵事后表现（P5 规格第 3 节，结构版本 2 起）：四张表都长期保留。"""

from __future__ import annotations

from sqlalchemy import Index
from sqlalchemy.orm import Mapped, mapped_column

from chain.storage.models import NARROW, Base

__all__ = [
    "BaselineLabelRow",
    "OutcomeEventRow",
    "OutcomeGiveupRow",
    "OutcomeRow",
]


class OutcomeEventRow(Base):
    """登记在册的哨兵事件（`quant.outcomes.OutcomeEvent`）：事件表到期清理后，统计靠它。"""

    __tablename__ = "sentinel_outcome_events"
    __table_args__ = NARROW

    event_id: Mapped[str] = mapped_column(primary_key=True)
    rule_id: Mapped[str]
    rule_version: Mapped[str]
    cat: Mapped[str]
    dir: Mapped[int]
    severity: Mapped[str]
    ts_ms: Mapped[int]
    price: Mapped[float | None]
    source: Mapped[str]


class OutcomeRow(Base):
    """一条事件在一个窗口上的事后表现，做多视角（`quant.outcomes.Outcome`）。"""

    __tablename__ = "sentinel_outcomes"
    __table_args__ = NARROW

    event_id: Mapped[str] = mapped_column(primary_key=True)
    window_h: Mapped[int] = mapped_column(primary_key=True)
    ret_pct: Mapped[float]
    mfe_pct: Mapped[float]
    mae_pct: Mapped[float]
    entry_px: Mapped[float]
    used: Mapped[int]
    expected: Mapped[int]
    filled_ms: Mapped[int]


class OutcomeGiveupRow(Base):
    """超过放弃期限仍填不上的（事件，窗口）：只记一次，不再重试。"""

    __tablename__ = "sentinel_outcome_giveups"
    __table_args__ = NARROW

    event_id: Mapped[str] = mapped_column(primary_key=True)
    window_h: Mapped[int] = mapped_column(primary_key=True)
    reason: Mapped[str]
    at_ms: Mapped[int]


class BaselineLabelRow(Base):
    """无条件基准的一格（`quant.labels.Label`）。

    行情库的 1 分钟条有保留期，事件登记没有：每次从 K 线重算的话，基准会比事件少掉早期那一段。
    `rule_version` 是事后表现规则的版本，换了规则就另算一套。
    """

    __tablename__ = "outcome_baseline_labels"
    __table_args__ = NARROW

    rule_version: Mapped[str] = mapped_column(primary_key=True)
    window_h: Mapped[int] = mapped_column(primary_key=True)
    t_ms: Mapped[int] = mapped_column(primary_key=True)
    entry_px: Mapped[float]
    ret_pct: Mapped[float]
    mfe_pct: Mapped[float]
    mae_pct: Mapped[float]
    used: Mapped[int]
    expected: Mapped[int]


Index("ix_sentinel_outcome_events_ts_ms", OutcomeEventRow.ts_ms)
