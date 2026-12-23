"""`chain.db` 的表定义 · CEX 估算层的六张表（规格 5.4 与第 4 节）。

约定见 `chain.storage.models`。
"""

from __future__ import annotations

from sqlalchemy.orm import Mapped, mapped_column

from chain.storage.models import NARROW, Base

__all__ = [
    "CexBigTradeRow",
    "CexLiqOrderRow",
    "CexMmrTierRow",
    "CexOiRow",
    "CexRatioRow",
    "CexTakerRow",
]


class CexOiRow(Base):
    """OI 历史点，**单边**（规格 3.2）。"""

    __tablename__ = "cex_oi"
    __table_args__ = NARROW

    venue: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    res: Mapped[str] = mapped_column(primary_key=True)
    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    oi_base: Mapped[float]
    oi_usd: Mapped[float]


class CexRatioRow(Base):
    """多空统计点；`long_share` 是多头占比 0–1。"""

    __tablename__ = "cex_ratios"
    __table_args__ = NARROW

    venue: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(primary_key=True)
    period: Mapped[str] = mapped_column(primary_key=True)
    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    long_share: Mapped[float]


class CexTakerRow(Base):
    """合约主动买卖量；`ts_ms` 是周期起点。"""

    __tablename__ = "cex_taker"
    __table_args__ = NARROW

    venue: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    res: Mapped[str] = mapped_column(primary_key=True)
    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    buy_base: Mapped[float]
    sell_base: Mapped[float]


class CexLiqOrderRow(Base):
    """带价格的强平单。接口没有稳定的唯一编号，用全部列作主键去重。"""

    __tablename__ = "cex_liq_orders"
    __table_args__ = NARROW

    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    venue: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    side: Mapped[str] = mapped_column(primary_key=True)
    price: Mapped[float] = mapped_column(primary_key=True)
    size_base: Mapped[float] = mapped_column(primary_key=True)
    price_kind: Mapped[str] = mapped_column(primary_key=True)


class CexMmrTierRow(Base):
    """维持保证金档位，每所每标的只留最新一份。"""

    __tablename__ = "cex_mmr_tiers"
    __table_args__ = NARROW

    venue: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    tier: Mapped[int] = mapped_column(primary_key=True)
    notional_cap_usd: Mapped[float]
    mmr: Mapped[float]
    max_leverage: Mapped[float]
    as_of_ms: Mapped[int]
    source: Mapped[str]


class CexBigTradeRow(Base):
    """大额主动成交单元。行数最多的一张表，时刻放在主键最前，按窗口读与清理都不需要额外索引。"""

    __tablename__ = "cex_big_trades"
    __table_args__ = NARROW

    open_ms: Mapped[int] = mapped_column(primary_key=True)
    venue: Mapped[str] = mapped_column(primary_key=True)
    price_bin: Mapped[float] = mapped_column(primary_key=True)
    tier: Mapped[int] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    buy_base: Mapped[float]
    sell_base: Mapped[float]
    n: Mapped[int]
