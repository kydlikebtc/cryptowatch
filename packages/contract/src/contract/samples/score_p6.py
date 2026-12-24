"""score-1.1 新增字段的样例：长历史检验的结论与影子对照（数字虚构）。

检验的区间止于 2025-07-31（之后的留出集没有打开过）。结论故意各种都有：同向显著、相反且显著、
不显著、样本不足、没有做过，页面要把每一种都照实写出来。
"""

from __future__ import annotations

from itertools import pairwise
from typing import Final

from contract.score import (
    FactorHistory,
    ScorePoint,
    ScoreView,
    TrainedSpan,
)
from contract.score_evidence import (
    EvidenceVerdict,
    EvidenceWindow,
    FactorEvidence,
    ScorerEvidence,
    ShadowTrack,
    VersionTrack,
)

_DAY_MS: Final = 86_400_000
_FOLDS: Final = 18
DEV_FROM_MS: Final = 1_640_995_200_000
DEV_TO_MS: Final = 1_753_920_000_000
"""开发区：2022-01-01 至 2025-07-31。训练与检验都不越过它的终点。"""
_DATA_HASH: Final = "5c0d7e91ab34"

# 一个窗口：(窗口 h, IC, t, 有效样本数, 同号折数, 是否过多重检验校正)
_Cell = tuple[int, float, float, int, int, bool]
_EVIDENCE: Final[dict[str, tuple[EvidenceVerdict, tuple[_Cell, ...]]]] = {
    "F_zspot_24h": ("opposite", (
        (4, -0.012, -0.94, 7_840, 10, False), (24, -0.052, -3.12, 1_306, 15, True),
        (72, -0.061, -2.71, 435, 14, True))),
    "S_ma55_dist": ("supports", (
        (4, 0.009, 0.71, 7_840, 10, False), (24, 0.044, 2.87, 1_306, 14, True),
        (72, 0.078, 3.35, 435, 16, True))),
    "P_funding_8h": ("supports", (
        (4, -0.011, -0.88, 7_840, 11, False), (24, -0.047, -2.93, 1_306, 15, True),
        (72, -0.039, -1.62, 435, 12, False))),
    "S_mom_24h": ("opposite", (
        (4, -0.038, -3.04, 7_840, 16, True), (24, -0.021, -1.27, 1_306, 11, False),
        (72, 0.006, 0.24, 435, 9, False))),
    "P_oi_chg_24h": ("insufficient", ((24, 0.083, 1.12, 38, 3, False),)),
    # 没有预设方向的因子：过了校正就归 supports，页面写明「没有预设方向」。
    "O_dvol_pct": ("supports", (
        (24, 0.031, 1.74, 1_306, 12, False), (72, 0.066, 2.81, 435, 15, True))),
}  # fmt: skip
"""写明结论的因子；其余长历史因子按不显著处理。"""
_FLAT: Final[tuple[_Cell, ...]] = (
    (4, 0.004, 0.33, 7_840, 9, False), (24, 0.013, 0.79, 1_306, 10, False),
    (72, 0.011, 0.46, 435, 10, False),
)  # fmt: skip
_SCORERS: Final[dict[str, tuple[EvidenceVerdict, tuple[_Cell, ...]]]] = {
    "scorer_v0_1": ("not_significant", (
        (4, -0.006, -0.47, 7_840, 10, False), (24, -0.017, -1.03, 1_306, 11, False),
        (72, 0.008, 0.35, 435, 9, False))),
    "scorer_v1_0": ("supports", (
        (24, 0.058, 3.41, 1_640, 16, True), (72, 0.071, 3.08, 547, 15, True))),
}  # fmt: skip

_SHADOW_DAYS: Final = 23
_SHADOW_DAYS_NEED: Final = 60
_SLOTS_PER_DAY: Final = 6
_SHADOW: Final = (4, 0.8841, 9, 27)
"""影子版本：（没有分数的格数, 平均覆盖率, 分档变化次数, 已回填的有方向格数）。"""
_AGREE_PCT: Final = 71.1
_LIVE_ALIGNED_RET_PCT: Final = -0.08


def _windows(cells: tuple[_Cell, ...]) -> tuple[EvidenceWindow, ...]:
    return tuple(
        EvidenceWindow(
            window_h=window_h,
            ic=ic,
            t_adj=t_adj,
            n_eff=n_eff,
            same_sign_folds=same_sign,
            folds=_FOLDS,
            passed_fdr=passed,
        )
        for window_h, ic, t_adj, n_eff, same_sign, passed in cells
    )


def factor_evidence(
    factor_id: str, history: FactorHistory, *, connected: bool
) -> FactorEvidence | None:
    """一个因子的检验结论：C 级没有长历史、未接入的没有数据，都没有做过检验。"""
    if history == "C" or not connected:
        return None
    if factor_id in _EVIDENCE:
        verdict, cells = _EVIDENCE[factor_id]
        return FactorEvidence(verdict=verdict, windows=_windows(cells))
    if history == "B":
        return FactorEvidence(verdict="insufficient", windows=())
    return FactorEvidence(verdict="not_significant", windows=_windows(_FLAT))


def scorer_evidence(version: str, *, trained: TrainedSpan | None) -> ScorerEvidence:
    """一个评分版本的检验结论。权重由回测定的版本，检验区间就是训练区间，必须标成样本内。"""
    verdict, cells = _SCORERS[version]
    return ScorerEvidence(
        from_ms=DEV_FROM_MS if trained is None else trained.from_ms,
        to_ms=DEV_TO_MS if trained is None else trained.to_ms,
        run_id="study-20250731-sample" if trained is None else trained.run_id,
        data_hash=_DATA_HASH,
        verdict=verdict,
        windows=_windows(cells),
        in_sample=trained is not None,
    )


def _live_track(live: ScoreView, points: tuple[ScorePoint, ...], as_of_ms: int) -> VersionTrack:
    """线上版本的计数直接由历史曲线数出：每个正式格都有分数。"""
    filled = [p for p in points if p.band != "neutral" and p.ts_ms <= as_of_ms - _DAY_MS]
    return VersionTrack(
        scorer_version=live.scorer_version,
        slots=len(points),
        null_slots=0,
        avg_coverage=live.coverage,
        band_changes=sum(a.band != b.band for a, b in pairwise(points)),
        filled_24h=len(filled),
        aligned_ret_24h_pct=_LIVE_ALIGNED_RET_PCT,
    )


def shadow_track(live: ScoreView, shadow: ScoreView, history: tuple[ScorePoint, ...]
                 ) -> ShadowTrack:  # fmt: skip
    """并行 23 天的对照：线上一版样本够、给出顺向收益，影子一版还不够。"""
    as_of_ms = history[-1].ts_ms
    since_ms = as_of_ms - _SHADOW_DAYS * _DAY_MS
    points = history[-(_SHADOW_DAYS * _SLOTS_PER_DAY + 1) :]
    null_slots, coverage, band_changes, filled = _SHADOW
    return ShadowTrack(
        since_ms=since_ms,
        days=_SHADOW_DAYS,
        days_need=_SHADOW_DAYS_NEED,
        agree_pct=_AGREE_PCT,
        rows=(
            _live_track(live, points, as_of_ms),
            VersionTrack(
                scorer_version=shadow.scorer_version,
                slots=len(points),
                null_slots=null_slots,
                avg_coverage=coverage,
                band_changes=band_changes,
                filled_24h=filled,
                aligned_ret_24h_pct=None,
            ),
        ),
    )
