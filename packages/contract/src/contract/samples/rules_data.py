"""样例规则：评分数值取自规格 4.2，信号口径取自 P5 规格的 v0.2；文案为自拟。

仅用于夹具，不是引擎的规则文件。
"""

from __future__ import annotations

from typing import Final

from contract.rules import (
    DualRules,
    DualTag,
    F1Rule,
    F2Rule,
    F3Rule,
    F4Rule,
    F5Rule,
    F6Rule,
    FactorRules,
    IntervalScore,
    PrefilterRules,
    ScoreTier,
    SignalRules,
    SqueezeRules,
    StageMeta,
    StageThresholds,
)


def _tiers(*pairs: tuple[float, int]) -> tuple[ScoreTier, ...]:
    return tuple(ScoreTier(threshold=threshold, score=score) for threshold, score in pairs)


_FACTORS: Final = FactorRules(
    f1=F1Rule(
        label="盘面结构",
        no_spot_score=20,
        interval_scores=(
            IntervalScore(interval_h=1, score=14),
            IntervalScore(interval_h=4, score=12),
        ),
    ),
    f2=F2Rule(label="中小盘换手", max_oi_m=36.0, ratio_lt=_tiers((0.2, 10), (0.4, 6))),
    f3=F3Rule(label="OI 暴增", doi_gte=_tiers((80.0, 26), (40.0, 20), (20.0, 14), (10.0, 6))),
    f4=F4Rule(
        label="费率与基差",
        funding_lte=_tiers((-0.05, 14), (-0.01, 8), (-0.005, 6)),
        basis_lte_pct=-0.35,
        basis_bonus=4,
    ),
    f5=F5Rule(
        label="筹码背离",
        ls_div_gte=_tiers((1.5, 8), (1.3, 6)),
        glb_ls_lt=0.95,
        glb_ls_bonus=4,
    ),
    f6=F6Rule(
        label="基因与洗盘",
        max_3d_gte=_tiers((80.0, 10), (45.0, 6)),
        dd_7d_min_pct=-45.0,
        dd_7d_max_pct=-10.0,
        dd_bonus=6,
    ),
)

_STAGES: Final = (
    StageMeta(
        code="PUMPING",
        label="暴拉中",
        description="24h 涨幅 ≥ 40%",
        action_hint="行情已在加速，追高风险大；只跟踪，等回踩或费率转正后再评估。",
    ),
    StageMeta(
        code="IGNITE",
        label="点火",
        description="24h 涨幅在 12%–40% 之间且总分 ≥ 52",
        action_hint="刚启动且筹码条件仍在，留意 OI 与负费率能否延续。",
    ),
    StageMeta(
        code="STEALTH",
        label="潜伏蓄势",
        description="总分 ≥ 56 且 24h 涨跌在 −10%–12% 之间",
        action_hint="价格未动但条件齐备，适合加入重点观察并设好提醒。",
    ),
    StageMeta(
        code="WASHOUT",
        label="洗盘回踩",
        description="30 日内有过 ≥ 60% 的 3 日涨幅、近 7 日回撤 ≤ −15%、24h 涨幅 < 12%",
        action_hint="有爆发基因的回调段，观察回撤是否企稳、OI 是否重新累积。",
    ),
    StageMeta(
        code="WATCH",
        label="观察",
        description="未命中以上任何阶段",
        action_hint="条件不足，仅列入观察。",
    ),
)

SAMPLE_RULES: Final = SqueezeRules(
    rule_version="v0.2",
    score_cap=100,
    list_min_score=40,
    factors=_FACTORS,
    stage_thresholds=StageThresholds(
        pumping_chg_24h_gte=40.0,
        ignite_chg_24h_gte=12.0,
        ignite_chg_24h_lt=40.0,
        ignite_score_gte=52,
        stealth_score_gte=56,
        stealth_chg_24h_gte=-10.0,
        stealth_chg_24h_lt=12.0,
        washout_max_3d_30d_gte=60.0,
        washout_dd_7d_lte=-15.0,
        washout_chg_24h_lt=12.0,
    ),
    stages=_STAGES,
    prefilter=PrefilterRules(
        min_vol_24h_usd=5_000_000.0,
        abs_chg_24h_gte_pct=8.0,
        funding_lte_pct=-0.005,
        include_no_spot=True,
        top_vol_rank=150,
        deep_scan_limit=150,
    ),
    dual=DualRules(
        strong_stages=("STEALTH", "IGNITE", "PUMPING"),
        neg_funding_lte_pct=-0.01,
        funding_diff_gte_pct=0.02,
        tags=(
            DualTag(prio=4, tag="🔥 双所强共振", description="两所阶段都是潜伏、点火或暴拉"),
            DualTag(prio=3, tag="🩸 双所负费共振", description="两所资金费率都 ≤ −0.01%"),
            DualTag(prio=2, tag="⚡ 费率差领跑", description="两所资金费率相差 ≥ 0.02 个百分点"),
            DualTag(prio=1, tag="⚖️ 双所同步观察", description="两所都入围但未命中以上条件"),
        ),
        max_price_diff_pct=5.0,
    ),
    signals=SignalRules(
        cooldown_h=6.0,
        windows_h=(4, 24, 48, 72),
        settle_delay_min=15,
        min_kline_coverage_pct=90.0,
        stats_days=7,
        max_rows=200,
        repeat_in_stage=False,
        stage_gap_min=30,
        perf_periods_d=(7, 90),
    ),
)
