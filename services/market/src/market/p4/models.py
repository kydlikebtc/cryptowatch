"""P4 在行情库里的表（规格 1.4）。

规矩（P3 的只读读取器依赖它们，不许破例）：

- 用自己的声明式基类 `P4Base`，不并入 `market.storage.models.Base`：行情库的迁移、清理、版本检查
  都不认识这些表，默认长期保留；
- 表名全部以 `p4_` 开头；不改、不加列于任何既有表；
- 表结构版本记在 `p4_kv` 的 `schema_version` 键里，**不动 `PRAGMA user_version`**。

时间一律 UTC 毫秒整数；缺数据为 NULL，绝不写 0。
"""

from __future__ import annotations

from typing import Final, cast

from sqlalchemy import Index, Table
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

__all__ = [
    "P4_SCHEMA_VERSION",
    "FactorValueRow",
    "KvRow",
    "MetricPointRow",
    "OutcomeEventRow",
    "OutcomeGiveupRow",
    "P4Base",
    "PivotComboStatRow",
    "PivotSampleRow",
    "ReplayOutcomeRow",
    "ScoreValueRow",
    "SentinelOutcomeRow",
    "p4_table",
]

P4_SCHEMA_VERSION: Final = 1
"""P4 表结构的版本。改表时加一，并在 `p4/storage.py` 里写升级步骤。"""


class P4Base(DeclarativeBase):
    """P4 自己的声明式基类。"""


def p4_table(model: type[P4Base]) -> Table:
    """模型对应的 Core 表。"""
    return cast("Table", model.__table__)


class MetricPointRow(P4Base):
    """原始量与 `p2.*` 序列的点；序列名见 `quant.factors.metrics.METRICS`。先写入的为准。"""

    __tablename__ = "p4_metric_points"

    metric: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    avail_ms: Mapped[int]
    value: Mapped[float | None]
    text: Mapped[str | None]


class FactorValueRow(P4Base):
    """因子面板的一个单元（字段含义见 `quant.factors.spec.FactorValue`）。"""

    __tablename__ = "p4_factor_values"

    symbol: Mapped[str] = mapped_column(primary_key=True)
    factor_id: Mapped[str] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    official: Mapped[bool]
    origin: Mapped[str]
    raw: Mapped[float | None]
    cat: Mapped[str | None]
    norm: Mapped[float | None]
    coverage: Mapped[float | None]
    baseline_n: Mapped[int]
    seed_share: Mapped[float]
    reason: Mapped[str | None]
    as_of_ms: Mapped[int | None]


class ScoreValueRow(P4Base):
    """评分，只追加：已存在的行不许改写。"""

    __tablename__ = "p4_score_values"

    symbol: Mapped[str] = mapped_column(primary_key=True)
    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    scorer_version: Mapped[str] = mapped_column(primary_key=True)
    config_hash: Mapped[str] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(primary_key=True)
    role: Mapped[str]
    official: Mapped[bool]
    score: Mapped[int | None]
    band: Mapped[str | None]
    coverage: Mapped[float]
    core_coverage: Mapped[float]
    contributions_json: Mapped[str]
    created_ms: Mapped[int]


class PivotSampleRow(P4Base):
    """疑似拐点的样本行：条件取值写入时冻结，之后只补 `is_pivot` / `decided_ms`。"""

    __tablename__ = "p4_pivot_rows"

    symbol: Mapped[str] = mapped_column(primary_key=True)
    bar_ms: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(primary_key=True)
    conditions_json: Mapped[str]
    is_pivot: Mapped[bool | None]
    decided_ms: Mapped[int | None]


class PivotComboStatRow(P4Base):
    """组合库每周重估的结果（字段含义见 `quant.pivots.combos.ComboStat`）。"""

    __tablename__ = "p4_pivot_combo_stats"

    week_ms: Mapped[int] = mapped_column(primary_key=True)
    combo_id: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(primary_key=True)
    n: Mapped[int]
    hits: Mapped[int]
    precision: Mapped[float | None]
    lb: Mapped[float | None]
    lift: Mapped[float | None]
    p: Mapped[float | None]
    qualified: Mapped[bool]
    active: Mapped[bool]
    streak: Mapped[int]
    activated_ms: Mapped[int | None]


class OutcomeEventRow(P4Base):
    """哨兵事件的副本：P2 的事件表只留 30 天，统计「全部」周期不能依赖它。"""

    __tablename__ = "p4_outcome_events"

    event_id: Mapped[str] = mapped_column(primary_key=True)
    rule_id: Mapped[str]
    rule_version: Mapped[str]
    cat: Mapped[str]
    dir: Mapped[int]
    severity: Mapped[str]
    ts_ms: Mapped[int]
    price: Mapped[float | None]


class SentinelOutcomeRow(P4Base):
    """一条事件在一个窗口上的事后表现，做多视角（见 `quant.outcomes.Outcome`）。"""

    __tablename__ = "p4_sentinel_outcomes"

    event_id: Mapped[str] = mapped_column(primary_key=True)
    window_h: Mapped[int] = mapped_column(primary_key=True)
    ret_pct: Mapped[float]
    mfe_pct: Mapped[float]
    mae_pct: Mapped[float]
    entry_px: Mapped[float]
    used: Mapped[int]
    expected: Mapped[int]
    filled_ms: Mapped[int]


class OutcomeGiveupRow(P4Base):
    """超过放弃期限仍填不上的（事件，窗口）：只记一次，不再重试。"""

    __tablename__ = "p4_outcome_giveups"

    event_id: Mapped[str] = mapped_column(primary_key=True)
    window_h: Mapped[int] = mapped_column(primary_key=True)
    reason: Mapped[str]
    at_ms: Mapped[int]


class ReplayOutcomeRow(P4Base):
    """长回放样本的事后表现；回放事件不进 `p4_outcome_events`，所以事件字段随行带上。"""

    __tablename__ = "p4_replay_outcomes"

    event_id: Mapped[str] = mapped_column(primary_key=True)
    window_h: Mapped[int] = mapped_column(primary_key=True)
    rule_id: Mapped[str]
    rule_version: Mapped[str]
    cat: Mapped[str]
    dir: Mapped[int]
    severity: Mapped[str]
    ts_ms: Mapped[int]
    price: Mapped[float | None]
    ret_pct: Mapped[float]
    mfe_pct: Mapped[float]
    mae_pct: Mapped[float]
    entry_px: Mapped[float]
    used: Mapped[int]
    expected: Mapped[int]
    filled_ms: Mapped[int]


class KvRow(P4Base):
    """各任务的游标、上次运行时刻与小段状态；`schema_version` 是保留键。"""

    __tablename__ = "p4_kv"

    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[str]
    updated_ms: Mapped[int]


Index("ix_p4_metric_points_avail", MetricPointRow.metric, MetricPointRow.symbol,
      MetricPointRow.avail_ms)  # fmt: skip
Index("ix_p4_factor_values_ts", FactorValueRow.symbol, FactorValueRow.ts_ms)
Index("ix_p4_outcome_events_ts", OutcomeEventRow.ts_ms)
