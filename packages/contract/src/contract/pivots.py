"""pivots 块 payload（P2 规格 3.4 / 第 5 节，`pivots-1.0`，cadence 900s）：三级已确认拐点。

ZigZag：小 / 中 / 大三级分别跑在 4H / 1D / 1W；价格从极值回撤 ≥ N × ATR14 即确认。
只用已收盘 K 线；确认时刻 = 触发那根 K 线的收盘时刻，确认后不再改写（无未来函数）。
"""

from __future__ import annotations

from itertools import pairwise
from typing import Literal, Self

from pydantic import Field, model_validator

from contract.base import FrozenModel, Ms, NonNegFloat, PosFloat

PivotLevelName = Literal["small", "mid", "large"]
PivotTimeframe = Literal["4h", "1d", "1w"]
PivotKind = Literal["high", "low"]

PIVOT_LEVELS: tuple[PivotLevelName, ...] = ("small", "mid", "large")
"""三级的固定顺序。"""


class PivotPoint(FrozenModel):
    """一个已确认拐点。"""

    kind: PivotKind
    price: PosFloat = Field(description="极值价（high 取 K 线最高，low 取最低）")
    extreme_ms: Ms = Field(description="极值所在 K 线的开盘时刻")
    confirmed_ms: Ms = Field(description="触发确认的那根 K 线的收盘时刻")
    swing_pct: float | None = Field(
        description="相对上一个已确认拐点的涨跌幅（high 为正、low 为负）；第一个拐点为 null"
    )
    swing_atr: NonNegFloat | None = Field(
        description="相对上一个已确认拐点的价差 ÷ 确认时的 ATR14；第一个拐点为 null"
    )

    @model_validator(mode="after")
    def _confirmed_after_extreme(self) -> Self:
        if self.confirmed_ms <= self.extreme_ms:
            raise ValueError("confirmed_ms 必须晚于 extreme_ms")
        return self


class PendingPivot(FrozenModel):
    """当前未确认的极值（候选拐点）。"""

    kind: PivotKind
    price: PosFloat
    ms: Ms = Field(description="极值所在 K 线的开盘时刻")
    retrace_atr: NonNegFloat = Field(description="最近收盘价自该极值的回撤 ÷ ATR14")
    need_atr: PosFloat = Field(description="确认所需的回撤倍数 N（即本级的 n）")


class PivotLevel(FrozenModel):
    """一级拐点。"""

    level: PivotLevelName
    timeframe: PivotTimeframe
    unit_usd: PosFloat | None = Field(
        description="波动单位 = 该周期当前 ATR14，美元；K 线不足为 null"
    )
    n: PosFloat = Field(description="确认倍数 N（规则配置：小 2.0 / 中 2.0 / 大 1.5）")
    confirmed: tuple[PivotPoint, ...] = Field(
        description="最近 5 个已确认拐点，按 confirmed_ms 升序（最后一个是最新的），高低交替"
    )
    pending: PendingPivot | None = Field(description="K 线不足以起算时为 null")

    @model_validator(mode="after")
    def _alternating(self) -> Self:
        kinds = [p.kind for p in self.confirmed]
        if any(a == b for a, b in pairwise(kinds)):
            raise ValueError("confirmed 必须高低交替")
        times = [p.confirmed_ms for p in self.confirmed]
        if times != sorted(times):
            raise ValueError("confirmed 必须按 confirmed_ms 升序")
        return self


class Suspected(FrozenModel):
    """疑似拐点模型的占位：P2 恒为 `{available: false, reason: "第 5 期"}`。"""

    available: bool
    reason: str | None


class PivotsBlock(FrozenModel):
    """pivots 块 payload。"""

    levels: tuple[PivotLevel, ...] = Field(description="固定三级，顺序 small / mid / large")
    suspected: Suspected
    rule_version: str = Field(min_length=1)

    @model_validator(mode="after")
    def _three_levels(self) -> Self:
        if tuple(level.level for level in self.levels) != PIVOT_LEVELS:
            raise ValueError(f"levels 必须依次为 {list(PIVOT_LEVELS)}")
        return self
