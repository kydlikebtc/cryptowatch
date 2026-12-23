"""结构规则表的模型（`rules/structure_v1.json`）：P2 规格第 3 节的全部阈值，不许写死在计算器里。

三个已验证的系数（破位确认 0.25、TP1 0.75、TP2 1.15 倍箱宽）也放在这里，但加载时校验它们
必须等于规格值——它们不是可调的自定基线。其余都是自定基线：换规则 = 换文件并改 `rule_version`。
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from contract import (
    BoosterId,
    LadderColumn,
    PhaseCode,
    PivotLevelName,
    PivotTimeframe,
    RangeTimeframe,
)
from market.domain import MarketKind, Venue
from market.domain_p2 import Timeframe
from market.rules.model import Pos, PosInt, Priority, RuleModel

__all__ = [
    "BarsRules",
    "BoosterRules",
    "BreakoutRules",
    "DivergenceRules",
    "LadderP2Category",
    "LadderP2Rules",
    "PhaseText",
    "PivotLevelRules",
    "PivotRules",
    "PrimarySeries",
    "RangeRules",
    "RangeTfRules",
    "StructureRules",
    "TrapRules",
    "WaveRules",
]

Coverage = Annotated[float, Field(gt=0, le=1)]
Pct = Annotated[float, Field(gt=0, le=100)]


class PrimarySeries(RuleModel):
    """结构计算用的主序列（规格：币安 U 本位永续）。"""

    venue: Venue
    market: MarketKind


class BarsRules(RuleModel):
    """K 线聚合。"""

    min_coverage: Coverage = Field(description="桶内现存 1m 条数占比低于它就不产出该条")


class RangeTfRules(RuleModel):
    """一个周期的箱体识别阈值。"""

    min_bars: PosInt = Field(description="候选箱体所需的连续已收盘 K 线根数")
    min_width_atr: Pos = Field(description="箱宽下限，ATR14 的倍数")
    max_width_atr: Pos = Field(description="箱宽上限，ATR14 的倍数")
    profile_bin_usd: Pos = Field(description="箱内成交量分布的档宽，美元")
    max_drift_ratio: float | None = Field(
        default=None,
        gt=0,
        le=1,
        description=(
            "成箱窗口净位移（首根开盘 → 末根收盘）÷ 窗口高低差的上限，超过即视为单边走势、"
            "不成箱；null 表示不设（规格 3.1 的现行口径）"
        ),
    )


class RangeRules(RuleModel):
    """动态箱体（规格 3.1）。"""

    timeframes: dict[RangeTimeframe, RangeTfRules]
    tol_w: Pos = Field(
        description="延续容差：边沿外 tol_w × 箱宽内仍算箱内（须等于 breakout.confirm_w）"
    )
    value_area_pct: Pct = Field(description="箱内价值区占比")
    profile_venues: tuple[Venue, ...] = Field(
        min_length=1, description="箱内成交量分布合成的永续场所"
    )
    history_max: PosInt = Field(description="状态里保留的已结束箱体个数上限")
    duration_min_samples: PosInt = Field(description="历史箱体少于它时 verdict 为 null")
    duration_short_pct: float = Field(description="vs_med_pct 低于它判为 short")
    duration_long_pct: float = Field(description="vs_med_pct 高于它判为 long")
    verdicts: dict[Literal["short", "typical", "long"], str]


class BreakoutRules(RuleModel):
    """破位与目标位（规格 3.2）。"""

    confirm_w: Pos = Field(description="破位确认位：边沿 ± confirm_w × 箱宽（已验证，0.25）")
    tp1_w: Pos = Field(description="TP1：边沿 ± tp1_w × 箱宽（已验证，0.75）")
    tp2_w: Pos = Field(description="TP2：边沿 ± tp2_w × 箱宽（已验证，1.15）")
    vol_base_days: Pos = Field(description="成交量基线天数（同场所同周期）")
    vol_min_bars: dict[RangeTimeframe, PosInt] = Field(description="基线窗口内至少要有的 K 线根数")
    vol_warm: Pos = Field(description="vol_rel < 它为 thin")
    vol_hot: Pos = Field(description="vol_rel > 它为 hot；之间为 warm")
    golden_from_h: Pos
    golden_to_h: Pos
    track_h: Pos = Field(description="破位后流程的最长跟踪小时数（自定基线）；超过即结束跟踪")
    history_max: PosInt


class PhaseText(RuleModel):
    """一个阶段的中文名与提示。"""

    label: str = Field(min_length=1)
    tip: str


class BoosterRules(RuleModel):
    """助推因子。"""

    base_days: Pos = Field(description="z 值 / 均量基线天数")
    min_base_days: Pos = Field(description="基线不足这么多天时该因子 available=false")
    dvol_days: Pos = Field(description="DVOL 分位的回看天数")
    dvol_min_points: PosInt = Field(description="DVOL 历史点数下限（日度）")
    volume_venues: tuple[Venue, ...] = Field(min_length=1)
    labels: dict[BoosterId, str]
    unavailable: dict[BoosterId, str] = Field(description="本期无数据源的因子 → 原因")
    accumulating: str = Field(min_length=1, description="基线不足时的 reading 文案")


class WaveRules(RuleModel):
    """波段 6 阶段（规格 3.3）。"""

    breakout_h: Pos = Field(description="破位确认阶段的时长：破位后 0 – breakout_h 小时")
    expansion_h: Pos = Field(description="流畅延伸阶段的上限：破位后 breakout_h – expansion_h 小时")
    history_max: PosInt
    phases: dict[PhaseCode, PhaseText]
    idle: PhaseText = Field(description="null 阶段（无箱体且不在破位后流程中）的文案")
    boosters: BoosterRules


class PivotLevelRules(RuleModel):
    """一级 ZigZag。"""

    timeframe: PivotTimeframe
    n_atr: Pos = Field(description="确认倍数 N")


class PivotRules(RuleModel):
    """三级已确认拐点（规格 3.4）。"""

    levels: dict[PivotLevelName, PivotLevelRules]
    show: PosInt = Field(description="每级输出最近几个已确认拐点")
    history_max: PosInt
    suspected_reason: str = Field(min_length=1)


class DivergenceRules(RuleModel):
    """CVD 背离（规格 3.5）。"""

    timeframe: Timeframe
    lookback: PosInt
    tentative_vol: Pos = Field(description="第二个极值那根 vol_rel 低于它 → tentative")
    confirm_bars: PosInt
    confirm_vol: Pos = Field(description="确认所需的顺向 K 线量能倍数")
    vol_base_days: Pos
    vol_min_bars: PosInt
    keep_h: Pos = Field(description="改判后的背离在状态与输出里保留的小时数")


class TrapRules(RuleModel):
    """套单识别（规格 3.6）。"""

    timeframe: Timeframe
    venues: tuple[Venue, ...] = Field(min_length=1)
    oi_pctl: Pct = Field(description="OI 增量的分位阈值（P90）")
    oi_base_days: Pos
    oi_min_samples: PosInt = Field(description="样本（4H 根数）少于它不判")
    oi_tolerance_min: Pos = Field(description="取 K 线开 / 收盘时刻 OI 快照的最大时间偏差，分钟")
    exit_vol: Pos = Field(description="离开成本区那根 vol_rel 低于它 → 先标 tentative")
    vol_base_days: Pos
    vol_min_bars: PosInt
    strength_bars: PosInt
    strength_strong: Pos
    strength_mid: Pos
    spot_venue: Venue = Field(description="强度用哪个场所的现货 CVD")
    track_h: Pos
    history_max: PosInt


class LadderP2Category(RuleModel):
    """梯度图的一个 P2 类别。"""

    name: str = Field(min_length=1)
    side: LadderColumn


class LadderP2Rules(RuleModel):
    """梯度图 1.1 的增量（规格第 5 节）。"""

    view_pct: Pct = Field(description="前端默认显示现价 ± 百分比内的条目")
    categories: dict[Literal["range", "div_trap", "pivot", "breakout"], LadderP2Category]
    range_priority: dict[Literal["edge", "brk", "poc", "va", "tp1", "tp2"], Priority]
    range_1h_penalty: Priority
    pivot_priority: dict[PivotLevelName, Priority]
    breakout_priority: Priority
    target_hit_priority: Priority
    divergence_priority: Priority
    trap_priority: Priority
    strength_high_min: Priority = Field(description="优先级不低于它的条目 strength 为 high")
    past_max_age_h: Pos = Field(description="已发生条目超过这个小时数就不再输出")


class StructureRules(RuleModel):
    """P2 结构引擎的全部规则。"""

    rule_version: str = Field(min_length=1)
    primary: PrimarySeries
    bars: BarsRules
    atr_period: PosInt
    range: RangeRules
    breakout: BreakoutRules
    wave: WaveRules
    pivots: PivotRules
    divergence: DivergenceRules
    traps: TrapRules
    ladder: LadderP2Rules
