"""P4 样例：score 块。因子得分、覆盖率与总分按规格 5.1 的公式从种子算出，互相自洽。"""

from __future__ import annotations

import math
from statistics import quantiles
from typing import Final, Literal

from contract.samples import terminal_data as td
from contract.samples.data import GENERATED_MS
from contract.samples.score_data import (
    CATEGORY_POINTS,
    FACTOR_SET_VERSION,
    FACTORS,
    LIVE_FACTOR_SET,
    PRIOR_SIGNS,
    SHADOW_FACTOR_SET,
    UNLICENSED,
    WEIGHTS,
    FactorSeed,
)
from contract.samples.score_p6 import (
    DEV_FROM_MS,
    DEV_TO_MS,
    factor_evidence,
    scorer_evidence,
    shadow_track,
)
from contract.score import (
    MAX_SCORE_HISTORY,
    MAX_TOP_FACTORS,
    Disclosure,
    FactorLayer,
    FactorRow,
    ScoreBand,
    ScoreBlock,
    ScoreConflict,
    ScorePoint,
    ScorePreview,
    ScoreRange,
    ScoreView,
    TopFactor,
    TrainedSpan,
)

type _Weight = tuple[int, Literal[1, -1, 0], FactorLayer]

_HOUR_MS: Final = 3_600_000
_DAY_MS: Final = 24 * _HOUR_MS
_STEP_MS: Final = 4 * _HOUR_MS
SCORE_AS_OF_MS: Final = GENERATED_MS - GENERATED_MS % _STEP_MS
"""样例时刻（10:00 UTC）之前最近的正式格：08:00 UTC。"""
_LIVE_DAYS: Final = 42
_LIVE_SINCE_MS: Final = SCORE_AS_OF_MS - _LIVE_DAYS * _DAY_MS
_REPLAYED_N: Final = 60
_TIERS: Final = ((0.67, 1.0), (0.33, 0.5))
_BANDS: Final[tuple[tuple[int, ScoreBand, str], ...]] = (
    (50, "strong_bull", "强多"),
    (15, "bull", "偏多"),
    (-14, "neutral", "中性"),
    (-49, "bear", "偏空"),
    (-100, "strong_bear", "强空"),
)
"""（分数下限，代码，名称），从高到低。"""
_NOTES: Final = (
    "权重与方向是预设的，不是由回测定的；分数是各因子按预设方向的合计，不代表历史胜率。",
    "用 2022-01-01 至 2025-07-31 的历史检验过：分数与之后的涨跌没有可靠的关系，"
    "和一直给 0 分没有明显区别（24 小时秩相关 -0.017，t 值 -1.03）。",
    "线上并行只能发现实现与口径问题，不构成统计显著性证明。",
    "部分因子的历史口径与线上口径不同（如已结算费率 / 预测费率）。",
    "稳定币市值因子的数据许可未确认，暂不计分。",
)
"""线上服务实际下发的几句：规则文件里过时的半句已经换掉，第二句由检验结论生成。

由 `services/market/tests/p4/test_score_samples.py` 与服务端的生成函数逐字核对。
"""


def _band(score: int) -> tuple[ScoreBand, str]:
    return next((code, label) for floor, code, label in _BANDS if score >= floor)


def _points(seed: FactorSeed) -> float | None:
    """规格 5.1：数值因子 weight × sign × 档位 × 正负号；类别因子 weight × 映射值。"""
    if seed.id not in WEIGHTS or seed.id in UNLICENSED or seed.reason is not None:
        return None
    weight, sign, _ = WEIGHTS[seed.id]
    if seed.norm is None:
        return weight * CATEGORY_POINTS[seed.id]
    mult = next((m for floor, m in _TIERS if abs(seed.norm) >= floor), 0.0)
    return weight * sign * mult * math.copysign(1, seed.norm) if mult else 0.0


def _factor_row(seed: FactorSeed) -> FactorRow:
    watch: _Weight = (0, PRIOR_SIGNS.get(seed.id, 0), "watch")
    weight, sign, layer = WEIGHTS.get(seed.id, watch)
    connected = seed.reason != "not_connected"
    return FactorRow(
        id=seed.id,
        family=seed.family,
        label=seed.label,
        layer=layer,
        history_class=seed.history,
        parity=seed.parity,
        raw=seed.raw,
        raw_unit=seed.raw_unit,
        norm=seed.norm,
        cat=seed.cat,
        coverage=seed.coverage if connected else None,
        reason=seed.reason,
        as_of_ms=SCORE_AS_OF_MS if connected else None,
        weight=weight,
        sign=sign,
        points=_points(seed),
        baseline_n=seed.baseline_n,
        seed_share=seed.seed_share,
        evidence=factor_evidence(seed.id, seed.history, connected=connected),
        prior_sign=sign,
    )


def _round_half_away(value: float) -> int:
    return int(math.copysign(math.floor(abs(value) + 0.5), value))


def _live_view(rows: tuple[FactorRow, ...]) -> ScoreView:
    scored = [(row, row.points) for row in rows if row.points is not None]
    used = sum(row.weight for row, _ in scored)
    core = sum(row.weight for row, _ in scored if row.layer == "core")
    core_total = sum(row.weight for row in rows if row.layer == "core")
    score = _round_half_away(100 * sum(points for _, points in scored) / used)
    band, label = _band(score)
    ranked = sorted(scored, key=lambda item: -abs(item[1]))
    return ScoreView(
        scorer_version="scorer_v0_1",
        config_hash="0f3a9c1d5e72",
        status="experimental",
        score=score,
        band=band,
        band_label=label,
        coverage=used / 100,
        core_coverage=core / core_total,
        n_used=len(scored),
        n_total=len(WEIGHTS),
        top=tuple(
            TopFactor(factor_id=row.id, label=row.label, points=points)
            for row, points in ranked[:MAX_TOP_FACTORS]
            if points
        ),
        conflict=ScoreConflict(active=False, reason=None),
        trained=None,
        evidence=scorer_evidence("scorer_v0_1", trained=None),
        factor_set_version=LIVE_FACTOR_SET,
    )


def _shadow_view(live: ScoreView) -> ScoreView:
    """影子版本：数字是虚构的，只为让前端有「回测定权」一态可渲染。"""
    trained = TrainedSpan(from_ms=DEV_FROM_MS, to_ms=DEV_TO_MS, run_id="fit-20260701-sample")
    return ScoreView(
        scorer_version="scorer_v1_0",
        config_hash="7b21e4d09c6f",
        status="calibrated",
        score=18,
        band="bull",
        band_label="偏多",
        coverage=live.coverage,
        core_coverage=live.core_coverage,
        n_used=9,
        n_total=11,
        top=live.top[:3],
        conflict=ScoreConflict(active=False, reason=None),
        trained=trained,
        evidence=scorer_evidence("scorer_v1_0", trained=trained),
        factor_set_version=SHADOW_FACTOR_SET,
    )


def _history(last: int) -> tuple[ScorePoint, ...]:
    """近 30 日每 4 小时一点：两个周期加一段漂移的确定性曲线，最后一点等于当前分数。"""
    points = []
    for back in range(MAX_SCORE_HISTORY - 1, -1, -1):
        drift = 14 * (1 - math.exp(-back / 20))
        wave = 40 * math.sin(back / 17) + 14 * math.sin(back / 5) + drift
        score = _round_half_away(last - wave)
        band, _ = _band(score)
        points.append(ScorePoint(ts_ms=SCORE_AS_OF_MS - back * _STEP_MS, score=score, band=band))
    return tuple(points)


def _replayed(live_since_ms: int) -> tuple[ScorePoint, ...]:
    """上线之前补算的一段，最后一格紧挨着上线那一格。"""
    points = []
    for back in range(_REPLAYED_N, 0, -1):
        score = _round_half_away(8 + 34 * math.sin(back / 11) + 9 * math.sin(back / 4))
        ts_ms = live_since_ms - back * _STEP_MS
        points.append(ScorePoint(ts_ms=ts_ms, score=score, band=_band(score)[0]))
    return tuple(points)


def _range(history: tuple[ScorePoint, ...]) -> ScoreRange:
    scores = [point.score for point in history]
    deciles = quantiles(scores, n=10, method="inclusive")
    return ScoreRange(
        min=min(scores), max=max(scores), p10=round(deciles[0], 1), p90=round(deciles[-1], 1)
    )


def build_score_block() -> ScoreBlock:
    """样例 score 块 payload：线上先验等权版 + 影子定权版 + 10:00 的小时预览。"""
    rows = tuple(_factor_row(seed) for seed in FACTORS)
    live = _live_view(rows)
    if live.score is None:  # pragma: no cover - 样例恒有分数
        raise ValueError("样例评分应当有值")
    history = _history(live.score)
    preview = live.score + 3
    shadow = _shadow_view(live)
    return ScoreBlock(
        symbol=td.SYMBOL,
        as_of_ms=SCORE_AS_OF_MS,
        factor_set_version=FACTOR_SET_VERSION,
        live=live,
        shadow=shadow,
        preview=ScorePreview(
            as_of_ms=GENERATED_MS, score=preview, band=_band(preview)[0], coverage=live.coverage
        ),
        history=history,
        range_30d=_range(history),
        factors=rows,
        disclosure=Disclosure(
            sample=None,
            ic=None,
            hypotheses_tested=None,
            holdout_checked=False,
            live_since_ms=_LIVE_SINCE_MS,
            live_days=_LIVE_DAYS,
            notes=_NOTES,
        ),
        shadow_track=shadow_track(live, shadow, history),
        replayed=_replayed(_LIVE_SINCE_MS),
    )
