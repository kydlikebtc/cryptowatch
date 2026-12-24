"""阶段判定（规格 4.2）：PUMPING → IGNITE → STEALTH → WASHOUT → WATCH，命中即止。纯函数。"""

from __future__ import annotations

from typing import Final

from contract import SqueezeRules, StageCode, StageMeta, StageThresholds

STAGE_ORDER: Final[tuple[StageCode, ...]] = ("PUMPING", "IGNITE", "STEALTH", "WASHOUT", "WATCH")
"""判定顺序，命中即止。PUMPING 只看涨幅；其余的，少算了分只会让结果往后挪、不会往前。"""


def decide_stage(
    *,
    chg_24h_pct: float,
    score: int,
    max_3d_30d_pct: float | None,
    dd_7d_pct: float | None,
    thresholds: StageThresholds,
) -> StageCode:
    """按固定顺序判定阶段；WASHOUT 需要的两个指标缺失时视为不命中。"""
    t = thresholds
    if chg_24h_pct >= t.pumping_chg_24h_gte:
        return "PUMPING"
    if t.ignite_chg_24h_gte <= chg_24h_pct < t.ignite_chg_24h_lt and score >= t.ignite_score_gte:
        return "IGNITE"
    if score >= t.stealth_score_gte and t.stealth_chg_24h_gte <= chg_24h_pct < t.stealth_chg_24h_lt:
        return "STEALTH"
    if (
        max_3d_30d_pct is not None
        and dd_7d_pct is not None
        and max_3d_30d_pct >= t.washout_max_3d_30d_gte
        and dd_7d_pct <= t.washout_dd_7d_lte
        and chg_24h_pct < t.washout_chg_24h_lt
    ):
        return "WASHOUT"
    return "WATCH"


def stage_meta(code: StageCode, rules: SqueezeRules) -> StageMeta:
    """阶段的展示文案。

    Raises:
        KeyError: 规则里没有这个阶段（`squeeze.rules.load_rules` 已保证不会发生）。
    """
    for meta in rules.stages:
        if meta.code == code:
            return meta
    raise KeyError(f"规则里缺少阶段 {code!r} 的文案")
