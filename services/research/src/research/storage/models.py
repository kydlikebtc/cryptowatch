"""研究库的表结构（P4 规格 4.1）。时刻一律 UTC 毫秒；缺数据为 NULL，不写 0。

只放表定义，不放查询：查询在各仓储里。表结构已定稿，要加列先改规格。
"""

from __future__ import annotations

from sqlalchemy import BigInteger, Boolean, Float, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

__all__ = [
    "BackfillCursorRow",
    "BarRow",
    "Base",
    "EventRow",
    "PanelMetaRow",
    "PanelValueRow",
    "PivotRow",
    "PointRow",
    "RunRow",
]


class Base(DeclarativeBase):
    """研究库自己的元数据，与行情库互不相干。"""


class BarRow(Base):
    """`r_bars`：已收盘 K 线，只存 15m 与 1h；更长周期由读取器聚合。"""

    __tablename__ = "r_bars"

    venue: Mapped[str] = mapped_column(String(24), primary_key=True)
    market: Mapped[str] = mapped_column(String(16), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(20), primary_key=True)
    tf: Mapped[str] = mapped_column(String(4), primary_key=True)
    open_ms: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    open: Mapped[float] = mapped_column(Float)
    high: Mapped[float] = mapped_column(Float)
    low: Mapped[float] = mapped_column(Float)
    close: Mapped[float] = mapped_column(Float)
    vol_base: Mapped[float] = mapped_column(Float)
    buy_base: Mapped[float | None] = mapped_column(Float)
    sell_base: Mapped[float | None] = mapped_column(Float)


class PointRow(Base):
    """`r_points`：标量序列。`avail_ms` 是可得时刻，读取一律按它过滤。"""

    __tablename__ = "r_points"

    metric: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(20), primary_key=True)
    ts_ms: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    avail_ms: Mapped[int] = mapped_column(BigInteger, index=True)
    value: Mapped[float | None] = mapped_column(Float)
    text: Mapped[str | None] = mapped_column(Text)


class BackfillCursorRow(Base):
    """`r_backfill_cursor`：断点续传。`cursor_ms` 之前（含）的数据已经落库。"""

    __tablename__ = "r_backfill_cursor"

    source: Mapped[str] = mapped_column(String(32), primary_key=True)
    series: Mapped[str] = mapped_column(String(96), primary_key=True)
    cursor_ms: Mapped[int] = mapped_column(BigInteger)
    updated_ms: Mapped[int] = mapped_column(BigInteger)


class PanelMetaRow(Base):
    """`r_panel_meta`：一份面板的出处。`origin` = seed（本库重算）/ live（线上导入）。"""

    __tablename__ = "r_panel_meta"

    panel_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(20))
    origin: Mapped[str] = mapped_column(String(8))
    factor_set_version: Mapped[str] = mapped_column(String(40))
    data_hash: Mapped[str] = mapped_column(String(64))
    from_ms: Mapped[int] = mapped_column(BigInteger)
    to_ms: Mapped[int] = mapped_column(BigInteger)
    built_ms: Mapped[int] = mapped_column(BigInteger)


class PanelValueRow(Base):
    """`r_panel`：面板的一个单元，与 `quant.factors.spec.FactorValue` 逐字段对应。

    `official` 不单存：由 `ts_ms` 推出。
    """

    __tablename__ = "r_panel"

    panel_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    factor_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts_ms: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    raw: Mapped[float | None] = mapped_column(Float)
    cat: Mapped[str | None] = mapped_column(String(48))
    norm: Mapped[float | None] = mapped_column(Float)
    coverage: Mapped[float | None] = mapped_column(Float)
    baseline_n: Mapped[int] = mapped_column(Integer)
    seed_share: Mapped[float] = mapped_column(Float)
    reason: Mapped[str | None] = mapped_column(String(24))
    as_of_ms: Mapped[int | None] = mapped_column(BigInteger)


class EventRow(Base):
    """`r_events`：长回放导入的哨兵事件，与 `quant.outcomes.OutcomeEvent` 逐字段对应。"""

    __tablename__ = "r_events"

    event_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    rule_id: Mapped[str] = mapped_column(String(48), index=True)
    rule_version: Mapped[str] = mapped_column(String(48))
    cat: Mapped[str] = mapped_column(String(16))
    dir: Mapped[int] = mapped_column(Integer)
    severity: Mapped[str] = mapped_column(String(8))
    ts_ms: Mapped[int] = mapped_column(BigInteger, index=True)
    price: Mapped[float | None] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(8))


class PivotRow(Base):
    """`r_pivots`：长回放导入的已确认拐点，与 `quant.exchange.PivotLine` 逐字段对应。"""

    __tablename__ = "r_pivots"

    level: Mapped[str] = mapped_column(String(8), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8), primary_key=True)
    extreme_ms: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    price: Mapped[float] = mapped_column(Float)
    confirmed_ms: Mapped[int] = mapped_column(BigInteger, index=True)


class RunRow(Base):
    """`r_runs`：运行登记，只追加。`finished_ms` 为 NULL 表示未完成或中途失败。"""

    __tablename__ = "r_runs"

    run_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    kind: Mapped[str] = mapped_column(String(24), index=True)
    started_ms: Mapped[int] = mapped_column(BigInteger)
    finished_ms: Mapped[int | None] = mapped_column(BigInteger)
    code_rev: Mapped[str] = mapped_column(String(48))
    data_hash: Mapped[str] = mapped_column(String(64))
    params_json: Mapped[str] = mapped_column(Text)
    n_hypotheses: Mapped[int] = mapped_column(Integer)
    holdout_unsealed: Mapped[bool] = mapped_column(Boolean)
    summary_json: Mapped[str | None] = mapped_column(Text)
