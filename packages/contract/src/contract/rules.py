"""评分规则 `SqueezeRules`：规格 4.2 的类型化表达。

规则文件（`squeeze/rules/*.json`）就是本模型的 JSON；引擎读它来算分，
发布器把它原样放进 squeeze 块，前端「6 因子逻辑」页直接渲染。
所有阈值都没有代码默认值，必须由规则文件给出；例外是 `SignalRules` 里 squeeze-1.1 新增的三项与
`DualRules` 里 squeeze-1.2 新增的 `max_price_diff_pct`，它们的默认值只为读旧快照。

分档约定：每个 `tuple[ScoreTier, ...]` 按「从严到宽」排列，取**第一个命中**的档位；
比较方向由字段名后缀决定（`_gte` 值 ≥ 阈值、`_lte` 值 ≤ 阈值、`_lt` 值 < 阈值）。
"""

from __future__ import annotations

from typing import Annotated, Self

from pydantic import Field, model_validator

from contract.base import (
    CrossPrio,
    FrozenModel,
    NonNegFloat,
    NonNegInt,
    PosFloat,
    Score,
    StageCode,
)


class ScoreTier(FrozenModel):
    """一个分档：命中 `threshold` 得 `score` 分。"""

    threshold: float
    score: NonNegInt


Tiers = Annotated[tuple[ScoreTier, ...], Field(min_length=1)]


class IntervalScore(FrozenModel):
    """资金费率结算间隔为 `interval_h` 小时时得 `score` 分。"""

    interval_h: Annotated[int, Field(gt=0)]
    score: NonNegInt


class F1Rule(FrozenModel):
    """F1 盘面结构：无现货加分，可与费率结算间隔加分叠加。"""

    label: str
    no_spot_score: NonNegInt
    interval_scores: tuple[IntervalScore, ...]


class F2Rule(FrozenModel):
    """F2 中小盘换手：仅当 OI ≤ `max_oi_m` 时，按 OI ÷ 24h 成交额分档。"""

    label: str
    max_oi_m: NonNegFloat = Field(description="适用的 OI 上限，百万美元")
    ratio_lt: Tiers = Field(description="oi_vol_ratio < 阈值")


class F3Rule(FrozenModel):
    """F3 OI 暴增：24h 与 48h 的 OI 变化取大者分档。"""

    label: str
    doi_gte: Tiers = Field(description="max(doi_24h_pct, doi_48h_pct) ≥ 阈值（百分数）")


class F4Rule(FrozenModel):
    """F4 费率与基差：负费率分档，基差足够负时再加分。"""

    label: str
    funding_lte: Tiers = Field(description="funding_pct ≤ 阈值（单期费率百分数）")
    basis_lte_pct: float = Field(description="basis_pct ≤ 此值时追加 basis_bonus")
    basis_bonus: NonNegInt


class F5Rule(FrozenModel):
    """F5 筹码背离：大户多空比 ÷ 全体多空比分档，全体多空比偏空时再加分。"""

    label: str
    ls_div_gte: Tiers = Field(description="ls_div = top_ls ÷ glb_ls ≥ 阈值")
    glb_ls_lt: float = Field(description="glb_ls < 此值时追加 glb_ls_bonus")
    glb_ls_bonus: NonNegInt


class F6Rule(FrozenModel):
    """F6 基因与洗盘：历史爆发力分档，近 7 日回撤落在区间内时再加分。"""

    label: str
    max_3d_gte: Tiers = Field(description="max_3d_30d_pct ≥ 阈值（百分数）")
    dd_7d_min_pct: float = Field(description="回撤区间下界（更负的一端），含")
    dd_7d_max_pct: float = Field(description="回撤区间上界，含")
    dd_bonus: NonNegInt


class FactorRules(FrozenModel):
    """6 个因子的规则。"""

    f1: F1Rule
    f2: F2Rule
    f3: F3Rule
    f4: F4Rule
    f5: F5Rule
    f6: F6Rule


class StageThresholds(FrozenModel):
    """阶段判定阈值；按 PUMPING → IGNITE → STEALTH → WASHOUT → WATCH 顺序，命中即止。

    涨跌幅与回撤是百分数，score 是总分。
    """

    pumping_chg_24h_gte: float
    ignite_chg_24h_gte: float
    ignite_chg_24h_lt: float
    ignite_score_gte: Score
    stealth_score_gte: Score
    stealth_chg_24h_gte: float
    stealth_chg_24h_lt: float
    washout_max_3d_30d_gte: float
    washout_dd_7d_lte: float
    washout_chg_24h_lt: float


class StageMeta(FrozenModel):
    """阶段的展示文案。"""

    code: StageCode
    label: str = Field(description="阶段中文名，即候选的 stage_label")
    description: str = Field(description="判定条件的文字说明")
    action_hint: str = Field(description="该阶段的操作提示，即候选的 action_hint")


class PrefilterRules(FrozenModel):
    """粗筛入围条件（自定基线）：成交额达标，且满足任一附加条件。"""

    min_vol_24h_usd: NonNegFloat = Field(description="24h 成交额下限，美元")
    abs_chg_24h_gte_pct: NonNegFloat = Field(description="|chg_24h_pct| ≥ 此值")
    funding_lte_pct: float = Field(description="funding_pct ≤ 此值")
    include_no_spot: bool = Field(description="无现货是否直接入围")
    top_vol_rank: NonNegInt = Field(description="成交额排名前 N 直接入围")
    deep_scan_limit: NonNegInt = Field(description="每所深扫数量上限")


class DualTag(FrozenModel):
    """一个双所标签。"""

    prio: CrossPrio
    tag: str = Field(description="标签文案，即 cross_tag")
    description: str


class DualRules(FrozenModel):
    """双所标签规则（自定基线）：按 prio 从高到低判定，取最高命中。"""

    strong_stages: tuple[StageCode, ...] = Field(description="prio 4：两所阶段都在此集合内")
    neg_funding_lte_pct: float = Field(description="prio 3：两所 funding_pct 都 ≤ 此值")
    funding_diff_gte_pct: NonNegFloat = Field(description="prio 2：|funding 差| ≥ 此值（百分点）")
    tags: Annotated[tuple[DualTag, ...], Field(min_length=4, max_length=4)]
    # squeeze-1.2 新增：默认值等于旧行为（不比价格），只为读旧快照；现行规则文件必须写明。
    max_price_diff_pct: PosFloat | None = Field(
        default=None,
        description=(
            "两所价格按倍数前缀换算后，|OKX ÷ 币安 − 1| 超过此值（百分数）就不配对、不给标签；"
            "null 表示不比较"
        ),
    )


class SignalRules(FrozenModel):
    """信号与归因参数（自定基线）。"""

    cooldown_h: NonNegFloat = Field(description="同 exchange+inst_id+stage 的去重冷却期，小时")
    windows_h: Annotated[tuple[int, ...], Field(min_length=1)] = Field(description="回填窗口，小时")
    settle_delay_min: NonNegInt = Field(description="窗口结束后再等多少分钟才回填")
    min_kline_coverage_pct: Annotated[float, Field(ge=0, le=100)] = Field(
        description="K 线数量低于预期的这个百分比则不回填"
    )
    stats_days: Annotated[int, Field(gt=0)] = Field(description="阶段统计回看天数")
    max_rows: Annotated[int, Field(gt=0)] = Field(description="块里下发的最近信号条数")
    # 以下三项 squeeze-1.1 新增：默认值等于旧行为，只为读旧快照；现行规则文件必须写明。
    repeat_in_stage: bool = Field(
        default=True,
        description="true：停留在同一阶段时，过了冷却期会再记一条；false：只在进入阶段时记",
    )
    stage_gap_min: NonNegInt = Field(default=0, description="阶段中断不超过这么多分钟仍算连续停留")
    perf_periods_d: tuple[Annotated[int, Field(gt=0)], ...] = Field(
        default=(), description="阶段事后表现的统计周期，天，升序不重复；空表示不统计"
    )

    @model_validator(mode="after")
    def _periods_ascending(self) -> Self:
        """重复的周期会让 `stage_perf` 的聚合键重复、整块发不出去：在加载规则时就拒绝。"""
        if list(self.perf_periods_d) != sorted(set(self.perf_periods_d)):
            raise ValueError(f"perf_periods_d 必须升序且不重复: {self.perf_periods_d}")
        return self


class SqueezeRules(FrozenModel):
    """评分规则全集。"""

    rule_version: str
    score_cap: Score = Field(description="总分封顶")
    list_min_score: Score = Field(description="WATCH 阶段候选进入榜单的最低分")
    factors: FactorRules
    stage_thresholds: StageThresholds
    stages: Annotated[tuple[StageMeta, ...], Field(min_length=5, max_length=5)]
    prefilter: PrefilterRules
    dual: DualRules
    signals: SignalRules
