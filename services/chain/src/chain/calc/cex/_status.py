"""批次的定向、位置与状态判定（规格 6.2 第 2 步与 6.3），全部是无状态的小函数。"""

from __future__ import annotations

import math
from typing import Final, Literal

from chain.calc.cex.types import Batch, CexHour, CostZone
from chain.calc.mathx import quadrant
from chain.rules import CexRules
from contract import BatchConfidence, BatchSide, BatchStatus, ClearedReason, PositionSide

__all__ = [
    "HOUR_MS",
    "TERMINAL",
    "Where",
    "classify",
    "cleared_reason",
    "closing_side",
    "confidence",
    "opening_side",
    "position_of",
    "recent_reduced",
    "zone_for",
]

HOUR_MS: Final = 3_600_000
TERMINAL: Final[frozenset[BatchStatus]] = frozenset({"cleared", "expired"})
_AGAINST: Final[frozenset[BatchStatus]] = frozenset(
    {"stopping_out", "underwater_holding", "underwater_reducing"}
)
_MAJORITY: Final = 0.5
"""「主要发生在」= 过半（定义，不是可调阈值）。"""

Where = Literal["favor", "against", "inside"]


def opening_side(hour: CexHour, atr: float | None, rules: CexRules) -> BatchSide:
    """增仓小时的方向（主动方）：CVD 为正且价格不跌为多，为负且价格不涨为空，其余不明。

    `|收 − 开|` 小于 `flat_atr_ratio × ATR` 视为平；ATR 还没攒够时只有完全没动才算平。
    """
    if hour.cvd_base is None or hour.cvd_base == 0:
        return "unknown"
    move = hour.close - hour.open
    flat = abs(move) < rules.direction.flat_atr_ratio * (atr or 0.0)
    if hour.cvd_base > 0:
        return "long" if flat or move >= 0 else "unknown"
    return "short" if flat or move <= 0 else "unknown"


def closing_side(hour: CexHour) -> PositionSide | None:
    """减仓小时平的是哪一侧：价跌且 CVD < 0 平多，价涨且 CVD > 0 平空，其余 None。"""
    if hour.d_oi is None or not hour.cvd_base:
        return None
    kind = quadrant(hour.close - hour.open, hour.d_oi, hour.cvd_base)
    if kind == "close_long":
        return "long"
    return "short" if kind == "close_short" else None


def confidence(cvd_base: float | None, vol_base: float, rules: CexRules) -> BatchConfidence:
    """方向置信度：|CVD| ÷ 成交量分档；缺买卖量或没有成交为低。"""
    if cvd_base is None or vol_base <= 0:
        return "low"
    share = abs(cvd_base) / vol_base
    if share >= rules.direction.conf_high:
        return "high"
    return "mid" if share >= rules.direction.conf_mid else "low"


def zone_for(hour: CexHour, side: BatchSide) -> CostZone:
    """该方向的估算成本区：方向性主动量加权 → 成交量加权 → 成交均价（整小时没有成交）。"""
    directional = {"long": hour.cost_long, "short": hour.cost_short, "unknown": None}[side]
    zone = directional or hour.cost_any
    return CostZone(hour.vwap, hour.vwap, hour.vwap) if zone is None else zone


def position_of(batch: Batch, close: float, atr: float | None, rules: CexRules) -> Where:
    """收盘价相对成本区的位置，带缓冲 `max(宽度 × 系数, ATR × 系数)`。

    方向不明的批次没有有利与不利之分，一律按区内。
    """
    width = batch.cost.hi - batch.cost.lo
    buffer = max(
        rules.status.buffer_width_ratio * width, rules.status.buffer_atr_ratio * (atr or 0.0)
    )
    above, below = close > batch.cost.hi + buffer, close < batch.cost.lo - buffer
    if batch.side == "unknown" or not (above or below):
        return "inside"
    return "favor" if above == (batch.side == "long") else "against"


def recent_reduced(batch: Batch, hour_open_ms: int, rules: CexRules) -> float:
    """`red_3h`：最近几个已收盘小时（含当前）被冲减的量 ÷ 初始规模。"""
    since_ms = hour_open_ms - (rules.status.red_window_h - 1) * HOUR_MS
    return math.fsum(r.amount_base for r in batch.reductions if r.open_ms >= since_ms) / (
        batch.size_base
    )


def cleared_reason(batch: Batch) -> ClearedReason:
    """出清原因：冲减过半发生在不利位置为止损、有利位置为止盈，否则平出。"""
    total = math.fsum(r.amount_base for r in batch.reductions)
    if batch.side == "unknown" or total <= 0:
        return "flat"
    share = {
        where: math.fsum(r.amount_base for r in batch.reductions if r.where == where) / total
        for where in ("against", "favor")
    }
    if share["against"] > _MAJORITY:
        return "stop"
    return "profit" if share["favor"] > _MAJORITY else "flat"


def classify(
    batch: Batch, *, close_ms: int, where: Where, red: float, rules: CexRules
) -> BatchStatus:
    """规格 6.3 的状态表：按顺序取第一个满足的。

    Args:
        batch: `status` 是上一根 1H 判出的状态，只用来识别「回本解套中」。
        close_ms: 当前 1H 的收盘时刻；批次年龄 = 它 − `first_ms`。
    """
    status = rules.status
    retained = batch.remaining_base / batch.size_base
    age_ms = close_ms - batch.first_ms
    if retained <= status.cleared_max:
        return "cleared"
    if age_ms > status.expire_h * HOUR_MS:
        return "expired"
    if batch.side == "unknown":
        return "unlabeled"
    holding = retained >= status.holding_min
    if where == "against":
        if red >= status.stop_red_min:
            return "stopping_out"
        return "underwater_holding" if holding else "underwater_reducing"
    if where == "favor":
        if red >= status.profit_red_min:
            return "taking_profit"
        return "in_profit_holding" if holding else "in_profit_reduced"
    if batch.status in _AGAINST:
        return "back_to_cost"
    return "fresh" if age_ms < status.fresh_h * HOUR_MS else "contested"
