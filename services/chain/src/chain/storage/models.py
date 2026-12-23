"""`chain.db` 的表定义 · 公共部分与 Hyperliquid 逐户持仓层（规格 5.4）。

- 列名与领域类型的字段名一一相同，读写时按名字直接对应（见 `chain.storage.codec`）；
- 时间一律 UTC 毫秒整数；主键即幂等键；
- 行窄、主键又长（含 42 个字符的地址）的表建成 `WITHOUT ROWID`：主键只存一份，体积约减半；
- 主键里列的先后按查询方式排（按时间窗读的表把时刻放在最前），键由哪些列组成与规格一致。

改这里的任何一列都要同时在 `chain.storage.migrate` 加一步迁移，不能只改定义。
"""

from __future__ import annotations

from typing import Final, cast

from sqlalchemy import Index, Table
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

__all__ = [
    "NARROW",
    "Base",
    "HlAddressRow",
    "HlAggSampleRow",
    "HlBudgetMinuteRow",
    "HlCohortDbRow",
    "HlFillRow",
    "HlLiqEventDbRow",
    "HlPositionChangeRow",
    "HlPositionCurRow",
    "HlProfileRow",
    "HlTrackedTradeRow",
    "table_of",
]

NARROW: Final = {"sqlite_with_rowid": False}
"""`WITHOUT ROWID`；只用于没有大文本列的表。"""


class Base(DeclarativeBase):
    """声明式基类；全部表登记在 `Base.metadata`。"""


def table_of(model: type[Base]) -> Table:
    """模型对应的 Core 表（本包只用 Core 读写，不用 ORM 会话）。"""
    return cast("Table", model.__table__)


class HlAddressRow(Base):
    """地址登记，每个已知地址一行，长期保留。"""

    __tablename__ = "hl_addresses"
    __table_args__ = NARROW

    address: Mapped[str] = mapped_column(primary_key=True)
    source: Mapped[str]
    first_seen_ms: Mapped[int]
    tier: Mapped[str]
    pinned: Mapped[bool]
    last_polled_ms: Mapped[int | None]
    last_ok_ms: Mapped[int | None]
    fail_count: Mapped[int]
    suspended_until_ms: Mapped[int | None]
    btc_size: Mapped[float | None]
    btc_ntl_usd: Mapped[float | None]
    account_value_usd: Mapped[float | None]
    month_pnl_usd: Mapped[float | None]
    month_roi_pct: Mapped[float | None]
    month_vlm_usd: Mapped[float | None]
    tag: Mapped[str | None]
    is_whale: Mapped[bool]
    tag_version: Mapped[str | None]


class HlPositionCurRow(Base):
    """每个地址 × 标的最新一份仓位与账户摘要。清零后保留一行 `size_base = 0`，仓位列为 NULL。"""

    __tablename__ = "hl_positions_cur"
    __table_args__ = NARROW

    address: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    ts_ms: Mapped[int]
    size_base: Mapped[float]
    entry_price: Mapped[float | None]
    position_usd: Mapped[float | None]
    unrealized_usd: Mapped[float | None]
    liq_price: Mapped[float | None]
    margin_mode: Mapped[str | None]
    leverage: Mapped[float | None]
    margin_used_usd: Mapped[float | None]
    funding_since_open_usd: Mapped[float | None]
    account_value_usd: Mapped[float]
    total_ntl_usd: Mapped[float]
    maint_margin_usd: Mapped[float]
    withdrawable_usd: Mapped[float]
    n_positions: Mapped[int]


class HlPositionChangeRow(Base):
    """仓位变化，只在数量变了时才有一行。"""

    __tablename__ = "hl_position_changes"
    __table_args__ = NARROW

    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    address: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    prev_size: Mapped[float]
    new_size: Mapped[float]
    entry_price: Mapped[float | None]
    liq_price: Mapped[float | None]
    mark_price: Mapped[float]
    account_value_usd: Mapped[float | None]
    cause: Mapped[str]


class HlAggSampleRow(Base):
    """每 60 秒一行的汇总。"""

    __tablename__ = "hl_agg_samples"
    __table_args__ = NARROW

    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    long_base: Mapped[float]
    short_base: Mapped[float]
    tracked_n: Mapped[int]
    coverage_pct: Mapped[float | None]
    mark_price: Mapped[float | None]
    oi_base: Mapped[float | None]


class HlTrackedTradeRow(Base):
    """被追踪地址参与的成交。"""

    __tablename__ = "hl_tracked_trades"
    __table_args__ = NARROW

    tid: Mapped[int] = mapped_column(primary_key=True)
    address: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str]
    ts_ms: Mapped[int]
    side: Mapped[str]
    action: Mapped[str]
    size_base: Mapped[float]
    price: Mapped[float]
    prev_size_base: Mapped[float]


class HlFillRow(Base):
    """画像对象的成交明细（全部标的）。"""

    __tablename__ = "hl_fills"
    __table_args__ = NARROW

    address: Mapped[str] = mapped_column(primary_key=True)
    tid: Mapped[int] = mapped_column(primary_key=True)
    symbol: Mapped[str]
    ts_ms: Mapped[int]
    price: Mapped[float]
    size_base: Mapped[float]
    side: Mapped[str]
    dir: Mapped[str]
    start_position_base: Mapped[float]
    closed_pnl_usd: Mapped[float]
    fee_usd: Mapped[float | None]
    crossed: Mapped[bool]
    oid: Mapped[int]
    hash: Mapped[str]
    liq_user: Mapped[str | None]
    liq_method: Mapped[str | None]


class HlProfileRow(Base):
    """地址画像，每个地址每个窗口一行。"""

    __tablename__ = "hl_profiles"
    __table_args__ = NARROW

    address: Mapped[str] = mapped_column(primary_key=True)
    window_days: Mapped[int] = mapped_column(primary_key=True)
    as_of_ms: Mapped[int]
    rounds_n: Mapped[int]
    win_rate_pct: Mapped[float | None]
    net_pnl_usd: Mapped[float]
    vlm_usd: Mapped[float]
    liq_n: Mapped[int]
    maker_pct: Mapped[float | None]
    fills_n: Mapped[int]
    tag: Mapped[str | None]
    rule_version: Mapped[str]
    cursor_ms: Mapped[int]


class HlCohortDbRow(Base):
    """成本带原班地址登记。"""

    __tablename__ = "hl_cohorts"
    __table_args__ = NARROW

    band_lo: Mapped[float] = mapped_column(primary_key=True)
    side: Mapped[str] = mapped_column(primary_key=True)
    address: Mapped[str] = mapped_column(primary_key=True)
    first_ms: Mapped[int]
    first_size_base: Mapped[float]
    closed_ms: Mapped[int | None]


class HlLiqEventDbRow(Base):
    """被追踪大户的强平识别记录（疑似 / 确认 / 排除都在）。"""

    __tablename__ = "hl_liq_events"
    __table_args__ = NARROW

    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    address: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str]
    side: Mapped[str]
    size_base: Mapped[float]
    price: Mapped[float]
    ntl_usd: Mapped[float]
    status: Mapped[str]
    method: Mapped[str | None]
    closed_pnl_usd: Mapped[float | None]
    prev_account_value_usd: Mapped[float | None]


class HlBudgetMinuteRow(Base):
    """每分钟的权重占用；`by_category_json` 是 {类别: 权重}。"""

    __tablename__ = "hl_budget_minutes"

    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    used: Mapped[int]
    peak_60s: Mapped[int]
    by_category_json: Mapped[str]
    n_429: Mapped[int]
    dropped: Mapped[int]


Index("ix_hl_tracked_trades_ts_ms", HlTrackedTradeRow.ts_ms)
Index("ix_hl_fills_address_ts_ms", HlFillRow.address, HlFillRow.ts_ms)
Index("ix_hl_fills_ts_ms", HlFillRow.ts_ms)
