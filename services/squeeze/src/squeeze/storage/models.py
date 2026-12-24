"""ORM 表定义（规格 4.4）：runs、candidates（每轮最新）、signals、signal_outcomes、stage_spells。

`signal_give_ups` 是内部簿记表（哪些窗口已放弃回填），不进契约。

改这里的结构要同时在 `squeeze.storage.migrate` 加一步；新列一律放在类的最后，并且可空或带数据库端
默认值。
"""

from __future__ import annotations

from sqlalchemy import ForeignKey, Index, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """声明式基类。"""


class RunRow(Base):
    __tablename__ = "runs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    started_ms: Mapped[int]
    finished_ms: Mapped[int]
    rule_version: Mapped[str]
    universe_binance: Mapped[int]
    universe_okx: Mapped[int]
    deep_binance: Mapped[int]
    deep_okx: Mapped[int]
    errors_json: Mapped[str]


class CandidateRow(Base):
    """最近一轮的候选；每轮整表替换。`snapshot_json` 是完整的 SqueezeCandidate。"""

    __tablename__ = "candidates"

    exchange: Mapped[str] = mapped_column(primary_key=True)
    inst_id: Mapped[str] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    position: Mapped[int]
    sym: Mapped[str]
    stage_code: Mapped[str]
    squeeze_score: Mapped[int]
    snapshot_json: Mapped[str]


class SignalRow(Base):
    __tablename__ = "signals"
    __table_args__ = (
        Index("ix_signals_key_time", "exchange", "inst_id", "stage_code", "triggered_ms"),
        Index("ix_signals_triggered_ms", "triggered_ms"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    exchange: Mapped[str]
    sym: Mapped[str]
    inst_id: Mapped[str]
    stage_code: Mapped[str]
    score: Mapped[int]
    price: Mapped[float]
    triggered_ms: Mapped[int]
    snapshot_json: Mapped[str]
    prev_stage_code: Mapped[str | None]
    """由哪个阶段进入；首次出现，或库升级之前的行，为 None。"""


class OutcomeRow(Base):
    __tablename__ = "signal_outcomes"
    __table_args__ = (UniqueConstraint("signal_id", "window_h", name="uq_outcome_signal_window"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    signal_id: Mapped[int] = mapped_column(ForeignKey("signals.id"), index=True)
    window_h: Mapped[int]
    ret_pct: Mapped[float]
    mfe_pct: Mapped[float]
    mae_pct: Mapped[float]
    filled_ms: Mapped[int]


class GiveUpRow(Base):
    """已放弃回填的窗口（超过放弃期限仍凑不齐 K 线，如合约下架）。"""

    __tablename__ = "signal_give_ups"
    __table_args__ = (UniqueConstraint("signal_id", "window_h", name="uq_give_up_signal_window"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    signal_id: Mapped[int] = mapped_column(ForeignKey("signals.id"), index=True)
    window_h: Mapped[int]
    at_ms: Mapped[int]


class StageSpellRow(Base):
    """每个合约最近一次所处的阶段：进入时刻与最近一次见到的时刻（UTC 毫秒）。

    `entered_ms` 为空表示进入时刻不明：第一次见到它时它已经在这个阶段里了。
    """

    __tablename__ = "stage_spells"

    exchange: Mapped[str] = mapped_column(primary_key=True)
    inst_id: Mapped[str] = mapped_column(primary_key=True)
    stage_code: Mapped[str]
    entered_ms: Mapped[int | None]
    last_seen_ms: Mapped[int]
