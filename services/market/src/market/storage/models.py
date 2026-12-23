"""ORM 表定义：1m 条、成交流桶、高周期 K 线、各类快照、订单簿、期权链、DVOL、稳定币市值。

主键即幂等键（场所 + 市场 + 标的 + 时刻），都是 SQLite 的 WITHOUT ROWID 友好的复合主键；
时间一律 UTC 毫秒整数。`book_walls` 与 `option_chains` 把档位 / 合约列表存成 JSON 文本。
"""

from __future__ import annotations

from typing import cast

from sqlalchemy import Index, Table
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """声明式基类。"""


def table_of(model: type[Base]) -> Table:
    """模型对应的 Core 表（批量 upsert 与聚合查询直接用 Core）。"""
    return cast("Table", model.__table__)


class Bar1mRow(Base):
    __tablename__ = "bars_1m"

    venue: Mapped[str] = mapped_column(primary_key=True)
    market: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    open_ms: Mapped[int] = mapped_column(primary_key=True)
    open: Mapped[float]
    high: Mapped[float]
    low: Mapped[float]
    close: Mapped[float]
    vol_base: Mapped[float]
    buy_base: Mapped[float | None]
    sell_base: Mapped[float | None]


class TradeBucketRow(Base):
    __tablename__ = "trade_buckets"

    venue: Mapped[str] = mapped_column(primary_key=True)
    market: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    open_ms: Mapped[int] = mapped_column(primary_key=True)
    buy_base: Mapped[float]
    sell_base: Mapped[float]
    trades: Mapped[int]
    complete: Mapped[bool]


class BarHtfRow(Base):
    __tablename__ = "bars_htf"

    venue: Mapped[str] = mapped_column(primary_key=True)
    market: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    interval: Mapped[str] = mapped_column(primary_key=True)
    open_ms: Mapped[int] = mapped_column(primary_key=True)
    open: Mapped[float]
    high: Mapped[float]
    low: Mapped[float]
    close: Mapped[float]
    vol_base: Mapped[float]


class OiSnapRow(Base):
    """OI 快照。表结构版本 3 起所有场所一律单边口径（见 `market.storage.migrate`）。"""

    __tablename__ = "oi_snaps"

    venue: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    oi_base: Mapped[float]
    oi_usd: Mapped[float]


class FundingSnapRow(Base):
    __tablename__ = "funding_snaps"

    venue: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    rate_pct: Mapped[float]
    interval_h: Mapped[float]
    next_funding_ms: Mapped[int | None]


class PriceSnapRow(Base):
    __tablename__ = "price_snaps"

    venue: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    mark_price: Mapped[float | None]
    index_price: Mapped[float | None]
    last_price: Mapped[float | None]
    spot_price: Mapped[float | None]


class BookRow(Base):
    """订单簿快照（挂单墙的原料）。每个序列只保留最近若干份，见 `MarketRepo`。"""

    __tablename__ = "book_walls"

    venue: Mapped[str] = mapped_column(primary_key=True)
    market: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    depth_pct: Mapped[float]
    covered_pct: Mapped[float]
    bids_json: Mapped[str]
    asks_json: Mapped[str]


class OptionChainRow(Base):
    """每个（场所，标的）只保留最近一次期权链快照。"""

    __tablename__ = "option_chains"

    venue: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    ts_ms: Mapped[int]
    index_price: Mapped[float]
    quotes_json: Mapped[str]


class DvolRow(Base):
    __tablename__ = "dvol_points"

    symbol: Mapped[str] = mapped_column(primary_key=True)
    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    value: Mapped[float]


class StablecoinCapRow(Base):
    __tablename__ = "stablecoin_caps"

    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    total_usd: Mapped[float]


Index("ix_bars_1m_open_ms", Bar1mRow.open_ms)
Index("ix_trade_buckets_open_ms", TradeBucketRow.open_ms)
Index("ix_oi_snaps_ts_ms", OiSnapRow.ts_ms)
Index("ix_funding_snaps_ts_ms", FundingSnapRow.ts_ms)
Index("ix_price_snaps_ts_ms", PriceSnapRow.ts_ms)
