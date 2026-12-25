"""规则 `liq_est_v1.json`：清算估算模型的参数、成带、校准门槛（规格第 7 节）。

全部参数是**未校准的先验**（自定基线）；校准门槛是起点值，没有数据支撑，待用户确认。
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Final, Literal, Self

from pydantic import Field, model_validator

from chain.rules._base import (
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
from contract import CEX_VENUES, LIQ_PROFILES, MAX_BANDS_PER_SIDE, MAX_SWEPT, CexVenue, LiqProfileId

__all__ = [
    "LIQ_EST_FILE",
    "BandRules",
    "CalibrationGrid",
    "CalibrationRules",
    "LeverageTier",
    "LiqEstRules",
    "LiqProfileRules",
    "MmrFallback",
    "NoiseRules",
    "ProfileResonanceRules",
    "SweptRules",
    "TakerShareRules",
    "load_liq_est_rules",
    "parse_liq_est_rules",
]

LIQ_EST_FILE: Final = "liq_est_v1.json"


class LeverageTier(RuleModel):
    """一个假设的杠杆档。"""

    lev: float = Field(gt=1)
    w: Unit = Field(description="权重")


class LiqProfileRules(RuleModel):
    """一档参数（规格 7.3）。"""

    window_h: PosInt
    half_life_h: Pos
    leverage: tuple[LeverageTier, ...] = Field(min_length=1, description="按 lev 升序，权重合计 1")

    @model_validator(mode="after")
    def _weights(self) -> Self:
        levs = [tier.lev for tier in self.leverage]
        if levs != sorted(set(levs)):
            raise ValueError("leverage 必须按 lev 严格升序")
        if not math.isclose(sum(tier.w for tier in self.leverage), 1.0, abs_tol=1e-9):
            raise ValueError("leverage 的权重合计必须为 1")
        return self


class NoiseRules(RuleModel):
    """|ΔOI| 小于 max(OI × oi_pct%, min_base) 的桶跳过（7.2 第 3 步）。"""

    oi_pct: Pct
    min_base: Pos = Field(description="标的币数量")


class TakerShareRules(RuleModel):
    """主动买占比 r 的截断（7.2 第 4 步）。"""

    lo: Unit
    hi: Unit
    default: Unit = Field(description="没有买卖量时取它")

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if not self.lo <= self.default <= self.hi:
            raise ValueError("须满足 lo ≤ default ≤ hi")
        return self


class MmrFallback(RuleModel):
    """档位接口取不到时用的维持保证金率（第 1 档）。"""

    mmr: float = Field(gt=0, lt=1, description="小数，0.004 表示 0.4%")
    source: str = Field(min_length=1, description="来源与录入日期")
    verified: bool = Field(description="是否核实过；未核实的要列进 README")


class BandRules(RuleModel):
    """成带（7.3）。"""

    model_bin_usd: Pos = Field(description="模型内部的价格桶宽")
    smooth_bins: PosInt = Field(description="滑动平均的桶数，奇数")
    range_pct: Pct = Field(description="只在现价 ± 这个百分比以内找带与输出 bins")
    high_pct: Pct = Field(description="峰值达到该侧桶值的这个分位为 high")
    med_pct: Pct
    max_per_side: PosInt = Field(le=MAX_BANDS_PER_SIDE)
    out_bin_usd: Pos = Field(description="块里 bins 的桶宽，须是 model_bin_usd 的整数倍")

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.smooth_bins % 2 == 0:
            raise ValueError("smooth_bins 必须是奇数")
        if self.med_pct >= self.high_pct:
            raise ValueError("med_pct 必须小于 high_pct")
        if self.out_bin_usd % self.model_bin_usd:
            raise ValueError("out_bin_usd 必须是 model_bin_usd 的整数倍")
        return self


class ProfileResonanceRules(RuleModel):
    """两档共振。"""

    bin_usd: Pos
    top_pct: Pct = Field(description="两档在同一个桶都进各自的前这个百分比")


class SweptRules(RuleModel):
    """已扫的带。"""

    window_h: PosInt
    actual_window_min: PosInt = Field(description="开始扫之前、扫完之后各多算多少分钟的实际强平额")
    max_items: PosInt = Field(le=MAX_SWEPT)


class CalibrationGrid(RuleModel):
    """网格搜索的候选值。"""

    half_life_h: tuple[Pos, ...] = Field(min_length=1)
    taker_clip: tuple[tuple[Unit, Unit], ...] = Field(min_length=1, description="(lo, hi) 候选")
    noise_oi_pct: tuple[Pct, ...] = Field(min_length=1)


class CalibrationRules(RuleModel):
    """校准与上线门槛（7.4）。"""

    fit_venue: CexVenue = Field(description="先在它上面拟合杠杆权重；其余场所只拟合折扣")
    train_days: PosInt
    test_days: PosInt
    min_lift: Pos
    min_spearman: Unit
    min_days: PosInt = Field(description="样本天数下限，不足时拒绝给出「已校准」")
    volatile_day_pct: Pct = Field(description="单日振幅超过它算大波动日")
    min_volatile_days: PosInt
    hit_ratio: Pos = Field(description="触及前后的实际强平额达到基准均值的多少倍算命中")
    hit_window_h: PosInt = Field(description="带生成后多少小时内被触及才参与统计")
    hit_baseline_days: PosInt = Field(description="基准均值的窗口")
    random_draws: PosInt = Field(description="对照组：每条带抽多少个同距离随机价位")
    random_seed: int = Field(description="固定随机种子，结果可复现")
    max_age_days: PosInt = Field(description="校准结果超过它视为 stale")
    grid: CalibrationGrid


class LiqEstRules(RuleDoc):
    """`liq_est_v1.json`。"""

    step_min: Literal[5] = Field(description="模型步长，与 OI 历史的粒度一致")
    profiles: dict[LiqProfileId, LiqProfileRules]
    noise: NoiseRules
    taker_share: TakerShareRules
    mmr_fallback: dict[CexVenue, MmrFallback]
    mmr_refresh_h: Pos
    min_history_ratio: Unit = Field(
        description="窗口内 OI 桶数不足应有数量的这个比例时，该所不参与该档合成"
    )
    bands: BandRules
    resonance: ProfileResonanceRules
    swept: SweptRules
    calibration: CalibrationRules
    unavailable: tuple[UnavailableText, ...]
    disclaimer: str = Field(min_length=1, description="未校准时的口径说明")
    disclaimer_calibrated: str = Field(min_length=1, description="校准达标后的口径说明")

    @model_validator(mode="after")
    def _keys(self) -> Self:
        if set(self.profiles) != set(LIQ_PROFILES):
            raise ValueError(f"profiles 的键必须是 {list(LIQ_PROFILES)}")
        if set(self.mmr_fallback) != set(CEX_VENUES):
            raise ValueError(f"mmr_fallback 的键必须是 {list(CEX_VENUES)}")
        return self


def parse_liq_est_rules(raw: str | bytes) -> LiqEstRules:
    """解析并校验；失败抛 `RuleFileError`。"""
    return parse_rule_doc(raw, LiqEstRules, LIQ_EST_FILE)


def load_liq_est_rules(path: Path | None = None) -> LiqEstRules:
    """读取；`path` 为 None 用包内默认。失败抛 `RuleFileError`。"""
    return load_rule_doc(LiqEstRules, LIQ_EST_FILE, path)
