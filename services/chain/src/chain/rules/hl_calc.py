"""规则 `hl_calc_v1.json`：覆盖率、清算地图、磁力、成本带、强平识别（规格 5.5 / 5.7，自定基线）。"""

from __future__ import annotations

from pathlib import Path
from typing import Final, Self

from pydantic import Field, model_validator

from chain.rules._base import (
    Pct,
    Pos,
    PosInt,
    RuleDoc,
    RuleModel,
    Unit,
    load_rule_doc,
    parse_rule_doc,
)
from contract import (
    COST_BAND_STATES,
    MAX_COST_BANDS,
    MAX_HL_LIQ_EVENTS,
    MAX_SMART_EVENTS,
    CostBandState,
)

__all__ = [
    "HL_CALC_FILE",
    "CostBandRules",
    "CoverageRules",
    "HlCalcRules",
    "HlEventListRules",
    "LiqDetectRules",
    "LiqMapRules",
    "MagnetRules",
    "load_hl_calc",
    "parse_hl_calc",
]

HL_CALC_FILE: Final = "hl_calc_v1.json"


class CoverageRules(RuleModel):
    """覆盖率分档。"""

    census_below_pct: Pct = Field(description="低于它为 census，各地图不出")
    ok_min_pct: Pct = Field(description="不低于它为 ok；中间为 warming")
    degraded_stale_pct: Pct = Field(description="过期名义额占比超过它、且曾经 ok → degraded")

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.census_below_pct >= self.ok_min_pct:
            raise ValueError("census_below_pct 必须小于 ok_min_pct")
        return self


class LiqMapRules(RuleModel):
    """清算地图。"""

    min_pos_usd: Pos = Field(description="只计名义额不小于它的仓位")
    bin_usd: Pos
    range_pct: Pct = Field(description="只输出现价 ± 这个百分比以内的档")


class MagnetRules(RuleModel):
    """清算磁力。"""

    range_pct: Pct
    threshold: Unit = Field(description="|bias| 达到它才算偏向一侧")
    min_usd: Pos = Field(description="两侧合计低于它时整体为 null")
    min_coverage_pct: Pct = Field(description="覆盖率低于它时整体为 null")


class CostBandRules(RuleModel):
    """成本带。"""

    width_usd: Pos
    range_pct: Pct = Field(description="带中点在现价 ± 这个百分比以内才输出")
    max_bands: PosInt = Field(le=MAX_COST_BANDS, description="超出时保留离现价最近的")
    mixed_diff_pct: Pct = Field(description="|多 − 空| ÷ max(多, 空) 小于它为 mixed")
    cohort_min_n: PosInt = Field(description="原班地址少于它时剩仓比例为 null")
    flow_window_h: Pos = Field(description="现价带加减仓的回看窗口")
    labels: dict[CostBandState, str]

    @model_validator(mode="after")
    def _labels_complete(self) -> Self:
        if set(self.labels) != set(COST_BAND_STATES) or not all(self.labels.values()):
            raise ValueError(f"labels 必须恰好覆盖 {list(COST_BAND_STATES)} 且非空")
        return self


class LiqDetectRules(RuleModel):
    """疑似强平的判定。"""

    min_drop_pct: Pct = Field(
        description="两次观测间仓位减少不少于它；要低于 20：大仓位每步只平 20%，取整后还略少一点"
    )
    px_tolerance_pct: Pct = Field(description="上次强平价允许落在期间价格区间外多远")
    min_ntl_usd: Pos = Field(description="减少的名义额不小于它")


class HlEventListRules(RuleModel):
    """块里两个事件列表的长度与回看窗口。"""

    max_smart: PosInt = Field(le=MAX_SMART_EVENTS)
    max_liq: PosInt = Field(le=MAX_HL_LIQ_EVENTS)
    window_h: Pos


class HlCalcRules(RuleDoc):
    """`hl_calc_v1.json`。"""

    coverage: CoverageRules
    liq_map: LiqMapRules
    magnet: MagnetRules
    cost_band: CostBandRules
    liq_detect: LiqDetectRules
    events: HlEventListRules

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.magnet.range_pct > self.liq_map.range_pct:
            raise ValueError("magnet.range_pct 不能大于 liq_map.range_pct")
        if self.magnet.min_coverage_pct < self.coverage.ok_min_pct:
            raise ValueError("magnet.min_coverage_pct 不能小于 coverage.ok_min_pct")
        return self


def parse_hl_calc(raw: str | bytes) -> HlCalcRules:
    """解析并校验；失败抛 `RuleFileError`。"""
    return parse_rule_doc(raw, HlCalcRules, HL_CALC_FILE)


def load_hl_calc(path: Path | None = None) -> HlCalcRules:
    """读取；`path` 为 None 用包内默认。失败抛 `RuleFileError`。"""
    return load_rule_doc(HlCalcRules, HL_CALC_FILE, path)
