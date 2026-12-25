"""`chain.db` 的表定义 · 成交明细与它的汇总（规格 5.4，P6 规格 4.4 起的结构）。

成交明细占掉整个库的绝大部分，这里为它省地方：
- 地址是 42 个字符，每行存一遍太贵，改存 `hl_fill_addresses` 里的整数编号；
- 主键按「地址编号 + 时刻」排，按地址取一段时间直接走主键，不再需要任何二级索引；
- 做市地址较早的明细折成按小时的汇总（`hl_fill_hours`），折到哪一刻记在 `folded_to_ms`。
"""

from __future__ import annotations

from sqlalchemy.orm import Mapped, mapped_column

from chain.storage.models import NARROW, Base

__all__ = ["HlFillAddressRow", "HlFillHourRow", "HlFillRow"]


class HlFillAddressRow(Base):
    """有成交明细的地址，编号从 1 起，长期保留。

    `folded_to_ms`：早于它的明细已经折成汇总并删除，不再收；从没折过为 NULL。
    """

    __tablename__ = "hl_fill_addresses"

    id: Mapped[int] = mapped_column(primary_key=True)
    address: Mapped[str] = mapped_column(unique=True)
    folded_to_ms: Mapped[int | None]


class HlFillRow(Base):
    """画像对象的成交明细（全部标的）。"""

    __tablename__ = "hl_fills"
    __table_args__ = NARROW

    addr_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    ts_ms: Mapped[int] = mapped_column(primary_key=True)
    tid: Mapped[int] = mapped_column(primary_key=True)
    symbol: Mapped[str]
    price: Mapped[float]
    size_base: Mapped[float]
    side: Mapped[str]
    dir: Mapped[str]
    start_position_base: Mapped[float]
    closed_pnl_usd: Mapped[float]
    fee_usd: Mapped[float | None]
    crossed: Mapped[bool]
    oid: Mapped[int]
    liq_user: Mapped[str | None]
    liq_method: Mapped[str | None]


class HlFillHourRow(Base):
    """做市地址较早的成交，按标的 × 小时折成一行；各列的含义见 `chain.domain.HlFillHour`。"""

    __tablename__ = "hl_fill_hours"
    __table_args__ = NARROW

    addr_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    hour_ms: Mapped[int] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(primary_key=True)
    fills_n: Mapped[int]
    vlm_usd: Mapped[float]
    maker_usd: Mapped[float]
    end_position_base: Mapped[float]
    head: Mapped[str | None]
    head_pnl_usd: Mapped[float]
    head_liq: Mapped[bool]
    rounds_n: Mapped[int]
    wins_n: Mapped[int]
    rounds_pnl_usd: Mapped[float]
    rounds_liq_n: Mapped[int]
    tail_pnl_usd: Mapped[float]
    tail_liq: Mapped[bool]
