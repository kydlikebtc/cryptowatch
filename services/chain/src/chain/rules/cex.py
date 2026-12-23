"""规则 `cex_v1.json`：小时聚合、估算批次、状态机、大户倾向、取数节奏（规格第 6 节，自定基线）。"""

from __future__ import annotations

from pathlib import Path
from typing import Final, Self

from pydantic import Field, model_validator

from chain.domain import DataRes
from chain.rules._base import (
    NonNeg,
    NonNegInt,
    Pct,
    Pos,
    PosInt,
    RuleDoc,
    RuleModel,
    UnavailableText,
    Unit,
    load_rule_doc,
    parse_rule_doc,
)
from contract import BATCH_STATUSES, CEX_VENUES, MAX_BATCH_ITEMS, BatchStatus, CexVenue

__all__ = [
    "CEX_FILE",
    "BaselineRules",
    "BatchCostRules",
    "BatchDisplayRules",
    "BatchMergeRules",
    "BatchStatusRules",
    "CexRules",
    "DirectionRules",
    "FetchRules",
    "HourRules",
    "LotRules",
    "ResonanceRules",
    "TiltBaseline",
    "TiltRules",
    "load_cex_rules",
    "parse_cex_rules",
]

CEX_FILE: Final = "cex_v1.json"


class HourRules(RuleModel):
    """小时聚合（规格 6.1）。"""

    cvd_min_minutes: PosInt = Field(le=60, description="一小时里有买卖量的分钟数至少这么多")
    atr_period: PosInt
    oi_tolerance_min: PosInt = Field(description="取整点 OI 时允许偏离多少分钟")


class BaselineRules(RuleModel):
    """显著小时的门槛（规格 6.2 第 1 步）。"""

    window_days: PosInt
    percentile: Pct
    min_oi_pct: Pct = Field(description="门槛不低于 OI 的这个百分比")
    min_hours: PosInt = Field(description="窗口内有效小时少于它则该所整体积累中")


class DirectionRules(RuleModel):
    """定向与置信度（第 2 步）。"""

    flat_atr_ratio: NonNeg = Field(description="|收 − 开| 小于它 × ATR 视为平")
    conf_high: Unit = Field(description="|CVD| ÷ 成交量达到它为高")
    conf_mid: Unit

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.conf_mid >= self.conf_high:
            raise ValueError("conf_mid 必须小于 conf_high")
        return self


class BatchCostRules(RuleModel):
    """成本区分位（第 4 步）。"""

    lo_pct: Pct
    hi_pct: Pct

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.lo_pct >= self.hi_pct:
            raise ValueError("lo_pct 必须小于 hi_pct")
        return self


class BatchMergeRules(RuleModel):
    """相邻显著小时的合并（第 5 步）。"""

    max_gap_h: NonNegInt = Field(description="两个显著小时之间至多隔几个小时")
    mid_atr_ratio: Pos = Field(description="成本中值相差不超过它 × ATR 也可合并")


class BatchStatusRules(RuleModel):
    """状态机（规格 6.3）。"""

    buffer_width_ratio: NonNeg = Field(description="缓冲 = max(它 × 成本区宽度, …)")
    buffer_atr_ratio: NonNeg = Field(description="缓冲 = max(…, 它 × ATR)")
    red_window_h: PosInt = Field(description="近几个已收盘小时的冲减量")
    cleared_max: Unit = Field(description="留存不高于它为出清")
    expire_h: PosInt = Field(description="年龄超过它归档")
    stop_red_min: Unit = Field(description="不利且近期冲减比例达到它 → 疑似止损")
    profit_red_min: Unit = Field(description="有利且近期冲减比例达到它 → 获利止盈中")
    holding_min: Unit = Field(description="留存达到它算「持有」，否则算「减过仓」")
    fresh_h: PosInt = Field(description="年龄小于它且在区内 → 新批次")
    cleared_show_h: PosInt = Field(description="出清之后还展示多少小时")


class LotRules(RuleModel):
    """在场 lot（第 6、7 步）。"""

    window_h: PosInt = Field(description="lot 的跟踪窗口，超过的剔除")


class BatchDisplayRules(RuleModel):
    """展示。"""

    max_items: PosInt = Field(le=MAX_BATCH_ITEMS)
    status_labels: dict[BatchStatus, str]

    @model_validator(mode="after")
    def _labels_complete(self) -> Self:
        if set(self.status_labels) != set(BATCH_STATUSES) or not all(self.status_labels.values()):
            raise ValueError(f"status_labels 必须恰好覆盖 {list(BATCH_STATUSES)} 且非空")
        return self


class ResonanceRules(RuleModel):
    """与 HL 头部成本带的共振（第 8 步）。"""

    top_n: PosInt = Field(description="取同方向名义额最大的几条 HL 成本带")
    min_overlap_pct: Pct = Field(description="批次成本区被覆盖的比例达到它为共振")


class TiltBaseline(RuleModel):
    """一所的倾向基线。"""

    period: DataRes
    window_days: PosInt

    @property
    def expected_samples(self) -> int:
        """窗口内应有的样本数。"""
        return self.window_days * (288 if self.period == "5m" else 24)


class TiltRules(RuleModel):
    """大户倾向（规格 6.4）。"""

    baseline: dict[CexVenue, TiltBaseline]
    min_sample_ratio: Unit = Field(description="样本数不足预期的这个比例时分位与 z 为 null")
    z_min: Pos = Field(description="共识判定的 |z| 门槛")
    notes: tuple[str, ...] = Field(min_length=1, description="口径说明，随块下发")

    @model_validator(mode="after")
    def _all_venues(self) -> Self:
        if set(self.baseline) != set(CEX_VENUES):
            raise ValueError(f"tilt.baseline 的键必须是 {list(CEX_VENUES)}")
        return self


class FetchRules(RuleModel):
    """5 分钟历史接口的取数节奏（规格 3.2）。"""

    delay_s: Pos = Field(description="每个 5 分钟边界之后多久取数")
    retries: NonNegInt = Field(description="新点没出现时至多再试几次")
    retry_gap_s: Pos


class CexRules(RuleDoc):
    """`cex_v1.json`。"""

    oi_side_factor: dict[CexVenue, Pos] = Field(
        description="接口值乘以它得到单边 OI（规格 3.2）；Bybit 直接取单边字段，恒为 1"
    )
    hours: HourRules
    baseline: BaselineRules
    direction: DirectionRules
    cost: BatchCostRules
    merge: BatchMergeRules
    status: BatchStatusRules
    lots: LotRules
    display: BatchDisplayRules
    resonance: ResonanceRules
    tilt: TiltRules
    fetch: FetchRules
    unavailable: tuple[UnavailableText, ...]
    venue_disabled_reason: str = Field(
        min_length=1, description="场所被 CHAIN_CEX_VENUES 剔除时的原因文案"
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if set(self.oi_side_factor) != set(CEX_VENUES):
            raise ValueError(f"oi_side_factor 的键必须是 {list(CEX_VENUES)}")
        if self.lots.window_h < self.status.expire_h:
            raise ValueError("lots.window_h 不能小于 status.expire_h，否则批次的 lot 会先被剔除")
        if self.baseline.min_hours > self.baseline.window_days * 24:
            raise ValueError("baseline.min_hours 超过了窗口的总小时数")
        return self


def parse_cex_rules(raw: str | bytes) -> CexRules:
    """解析并校验；失败抛 `RuleFileError`。"""
    return parse_rule_doc(raw, CexRules, CEX_FILE)


def load_cex_rules(path: Path | None = None) -> CexRules:
    """读取；`path` 为 None 用包内默认。失败抛 `RuleFileError`。"""
    return load_rule_doc(CexRules, CEX_FILE, path)
