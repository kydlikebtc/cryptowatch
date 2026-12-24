"""P6 新增的表（表结构版本 4）：官方小时主动买卖量、成交回补的批次记录。"""

from __future__ import annotations

from sqlalchemy import Index
from sqlalchemy.orm import Mapped, mapped_column

from market.storage.models import Base

__all__ = ["TakerHourRow", "TradeFillRow"]


class TakerHourRow(Base):
    """交易所公布的小时主动买卖量；分钟不齐的小时用它做持仓归因。"""

    __tablename__ = "taker_hours"

    venue: Mapped[str] = mapped_column(primary_key=True)
    market: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    open_ms: Mapped[int] = mapped_column(primary_key=True)
    buy_base: Mapped[float]
    sell_base: Mapped[float]


class TradeFillRow(Base):
    """成交回补的批次记录，字段含义见 `market.domain_p6.TradeFillBatch`。"""

    __tablename__ = "trade_fill_batches"

    venue: Mapped[str] = mapped_column(primary_key=True)
    market: Mapped[str] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    start_ms: Mapped[int] = mapped_column(primary_key=True)
    end_ms: Mapped[int]
    status: Mapped[str]
    first_trade_id: Mapped[int]
    last_trade_id: Mapped[int]
    trades: Mapped[int]
    written: Mapped[int]
    overlap_minutes: Mapped[int]
    overlap_dev_pct: Mapped[float | None]
    volume_dev_pct: Mapped[float]
    checked_ms: Mapped[int]
    retry_ms: Mapped[int]


Index("ix_taker_hours_open_ms", TakerHourRow.open_ms)
Index("ix_trade_fill_batches_end_ms", TradeFillRow.end_ms)
