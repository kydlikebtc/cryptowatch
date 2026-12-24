"""自定基线规则表的模型（P1 规格里所有「自定基线 / 配置」的阈值都在这里，不许写死在计算器里）。

规则文件是本模型的 JSON（`rules/v1.json`），带 `rule_version`；换规则 = 换文件并改版本号。
规则基类 `RuleModel` 与取值约束 `Pos` / `PosInt` 在 `sentinelkit.rulemodel`，这里原样再导出。
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from contract import Tone
from sentinelkit.rulemodel import Pos as Pos
from sentinelkit.rulemodel import PosInt as PosInt
from sentinelkit.rulemodel import RuleModel as RuleModel

Direction = Literal["up", "down", "flat"]
Priority = Annotated[int, Field(ge=0, le=100)]


class KpiRules(RuleModel):
    """KPI 条。"""

    atr_period: PosInt = Field(description="Wilder ATR 的周期")
    ma_period: PosInt = Field(description="日线均线周期")
    maxpain_window_h: Pos = Field(description="痛点磁吸只看剩余小时数不超过它的交割日")


class FundingLevel(RuleModel):
    """费率水位：`rate_8h_pct ≥ min_rate_8h_pct` 的最高一档命中。"""

    code: str = Field(min_length=1)
    label: str = Field(min_length=1)
    min_rate_8h_pct: float | None = Field(description="下限（含）；最低一档为 null")
    tone: Tone | None = Field(description="该水位强制使用的色调；null 表示用 motion 的色调")


class FundingMotion(RuleModel):
    """4h OI 变化方向 × 4h 价格方向 → 文案。"""

    oi: Direction
    px: Direction
    code: str = Field(min_length=1)
    label: str = Field(min_length=1)
    tone: Tone


class FundingRules(RuleModel):
    """费率状态：代码 `"{level.code}_{motion.code}"`，标签 `"{level.label}·{motion.label}"`。"""

    levels: tuple[FundingLevel, ...] = Field(
        description="按 min_rate_8h_pct 降序，最后一档下限为 null"
    )
    motions: tuple[FundingMotion, ...] = Field(description="oi × px 的全部 9 种组合")
    oi_flat_pct: Annotated[float, Field(ge=0)] = Field(description="|4h OI 变化| 小于它视为持平")
    px_flat_pct: Annotated[float, Field(ge=0)] = Field(description="|4h 价格变化| 小于它视为持平")
    lookback_tolerance_min: Pos = Field(description="取 N 小时前的快照时允许的最大时间偏差，分钟")


class OiRules(RuleModel):
    """OI 逐小时归因。"""

    flat_oi_base: Annotated[float, Field(ge=0)] = Field(
        description="|小时 ΔOI|（单边口径，标的币数量）小于它的小时不计入"
    )
    min_hours: PosInt = Field(
        description="24 个小时里至少要有多少个小时可归因，否则 flow_24h 为 null"
    )
    min_hour_minutes: Annotated[int, Field(ge=1, le=60)] = Field(
        description="一小时内至少多少分钟有买卖量才归因该小时（60 根价格另须齐全）"
    )
    dominant_share: Annotated[float, Field(gt=0, le=1)] = Field(
        description="某一类占比达到它才在 verdict 里称「为主」"
    )
    verdict_labels: dict[str, str] = Field(description="open_long / close_long / … / mixed → 中文")


class SpotRules(RuleModel):
    """现货主动净买卖。"""

    zone_bucket_usd: Pos
    zone_top_n: PosInt
    wall_bucket_usd: Pos
    wall_top_n: PosInt
    wall_depth_pct: Pos = Field(description="挂单墙只看现价 ±该百分比以内")
    wall_stable_min_ratio: Annotated[float, Field(gt=0, le=1)] = Field(
        description="上一轮同价位的挂单量至少是本轮的这个比例才算「上一轮就在」（stable）"
    )
    base_short_days: PosInt
    base_long_days: PosInt
    min_hour_minutes: Annotated[int, Field(ge=1, le=60)] = Field(
        description="一小时内至少多少分钟有买卖量才算该小时完整"
    )
    min_window_coverage: Annotated[float, Field(gt=0, le=1)] = Field(
        description="窗口内完整小时占比达到它才输出，否则为 null（积累中）"
    )


class BasisAlertRule(RuleModel):
    """基差告警的一档：|val_pct| 与 |z30| 同时达到。"""

    abs_val_pct: Pos
    abs_z: Pos


class BasisRules(RuleModel):
    """永续基差。"""

    primary_venue: Literal["binance", "bybit", "okx"]
    stats_days: PosInt
    series_step_min: PosInt = Field(description="24h 序列与 30 日统计的抽样步长，分钟")
    min_stats_coverage: Annotated[float, Field(gt=0, le=1)] = Field(
        description="30 日窗口内有效样本占比达到它才输出 z30 / mean30 / std30"
    )
    regular: BasisAlertRule
    super_: BasisAlertRule = Field(alias="super")


class VpPeriodRule(RuleModel):
    """一个周期的成交量分布参数。"""

    bin_usd: Pos
    naked_lookback: PosInt = Field(description="裸 POC 回看多少个历史周期")


class VpRules(RuleModel):
    """成交量分布。"""

    venues: tuple[Literal["binance", "bybit", "okx"], ...] = Field(min_length=1)
    value_area_pct: Annotated[float, Field(gt=0, le=100)]
    min_period_coverage: Annotated[float, Field(gt=0, le=1)] = Field(
        description="周期内 1m 条数占应有条数的比例达到它才算完整，否则该周期为 null"
    )
    day: VpPeriodRule
    week: VpPeriodRule
    month: VpPeriodRule


class OptionsRules(RuleModel):
    """期权。"""

    dealer_assumption: str = Field(min_length=1)
    gex_move_pct: Pos = Field(description="GEX 口径里的标的波动幅度，百分数（规格为 1）")
    flip_grid_range_pct: Pos = Field(description="gamma_flip 网格：标的价 ±该百分比")
    flip_grid_step_usd: Pos
    skew_target_days: Pos
    skew_delta: Annotated[float, Field(gt=0, lt=0.5)]
    levels_window_h: Pos = Field(description="只为剩余小时数不超过它的交割日生成逐交割日价位")
    min_iv_pct: Pos = Field(description="mark_iv 低于它的合约视为无效，不参与希腊值计算")


class LadderRules(RuleModel):
    """梯度图优先级。"""

    bucket_usd: Pos
    strength_high_min: Priority
    period_base: dict[Literal["month", "week", "day"], Priority]
    poc_bonus: Priority
    prev_penalty: Priority
    naked_base: dict[Literal["month", "week", "day"], Priority]
    option_base: Priority
    option_share_weight: Annotated[float, Field(ge=0)]
    chain_level: Priority
    wall: dict[Literal["stable", "new"], Priority]
    categories: dict[str, str] = Field(description="类别 id → 中文名，顺序即展示顺序")


class MacroUnavailable(RuleModel):
    """本期未接入的宏观条目。"""

    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class MacroRules(RuleModel):
    """宏观。"""

    stablecoin_title: str = Field(min_length=1)
    stablecoin_source: str = Field(min_length=1)
    change_days: PosInt
    unavailable: tuple[MacroUnavailable, ...]


class MarketRules(RuleModel):
    """market 服务的全部自定基线规则。"""

    rule_version: str = Field(min_length=1)
    kpi: KpiRules
    funding: FundingRules
    oi: OiRules
    spot: SpotRules
    basis: BasisRules
    vp: VpRules
    options: OptionsRules
    ladder: LadderRules
    macro: MacroRules
