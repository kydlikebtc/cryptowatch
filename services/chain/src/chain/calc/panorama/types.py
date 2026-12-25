"""`calc/panorama` 的输入。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from chain.calc.panorama.entries import EntryFill
from chain.domain import BigTradeCell, HlTrackedTrade, LiqMinute, MktBar1m, OiPoint
from contract import CexVenue

__all__ = ["PanoramaInputs"]


@dataclass(frozen=True, slots=True)
class PanoramaInputs:
    """组装 `panorama` 块需要的全部输入，窗口都覆盖最长的视图（7 天）再多一个 5 分钟桶。

    Attributes:
        now_ms: 本轮时刻；只输出右边界不晚于它的列。
        bars: 序列键（`SeriesRef.key`，如 "binance.perp"）→ 1 分钟条，升序；至少含主序列与
            `net_series`，缺键视为没有数据。
        oi: 场所 → 单边 OI 点（5m 优先，可混 1h），升序；只放启用的场所。
        venues: 启用的场所；OI 泳道与四象限要求它们在该时刻**都有值**才合计。
        tracked_trades: 被追踪地址的成交，升序；HL 层停用为 None（`hl` 层为 null）。
        liq_minutes: 强平桶，升序；只读市场库不可用为 None（两条强平泳道为 null）。
        big_cells: 大额成交单元，升序。
        big_since_ms: 大额成交采集上线后的第一分钟；没有数据为 None（`big` 层为 null）。
        net_max_lag_ms: 净量的某条序列比最新的那条落后超过它就算停更，整条不参与。
        net_min_cover_pct: 每条参与序列在一列里至少要有这么多比例的分钟，否则该列净量为 null；
            强平泳道用同一个门槛，收全的分钟不够时没收到强平的那一侧为 null（收到的照给）。
        entries: 被追踪地址的加仓，按时刻升序；HL 停用为 None（`hl_entry` 为 null）。
        hl_mark_px: 发布时刻的 HL 标记价；取不到新鲜的为 None（`hl_entry` 为 null）。
        entries_since_ms: 窗口里最早一笔被追踪成交所在的分钟，加仓统计实际从它算起；没有成交、
            或不知道为 None。
    """

    symbol: str
    now_ms: int
    bars: Mapping[str, tuple[MktBar1m, ...]]
    oi: Mapping[CexVenue, tuple[OiPoint, ...]]
    venues: tuple[CexVenue, ...]
    tracked_trades: tuple[HlTrackedTrade, ...] | None
    liq_minutes: tuple[LiqMinute, ...] | None
    big_cells: tuple[BigTradeCell, ...]
    big_since_ms: int | None
    net_max_lag_ms: int = 600_000
    net_min_cover_pct: float = 90.0
    entries: tuple[EntryFill, ...] | None = None
    hl_mark_px: float | None = None
    entries_since_ms: int | None = None
