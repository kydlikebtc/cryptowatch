"""squeeze-1.1 新增字段的样例：结构化触发项、阶段进入时刻、分窗口的阶段事后表现（数字虚构）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from contract.base import StageCode
from contract.rules import SqueezeRules
from contract.samples.data import CandidateSeed
from contract.samples.sentinel_stats_sample import window_stats
from contract.squeeze import HitCode, SignalRow, StagePerf, TriggerHit

_STATS_ORDER: Final[tuple[StageCode, ...]] = ("PUMPING", "IGNITE", "STEALTH", "WASHOUT")
"""事后表现只有这四个阶段：WATCH 不记信号。"""
_ABS_RET: Final = {4: 4.1, 24: 9.8, 48: 13.6, 72: 16.9}
"""各窗口的平均 |收益|，百分数；其余幅度按它推。"""
_LONG_PERIOD_D: Final = 90


@dataclass(frozen=True, slots=True)
class _PerfSeed:
    """长周期一行：信号数、各窗口已回填数、胜率、与前一次重叠的占比。"""

    stage: StageCode
    n: int
    filled: tuple[int, int, int, int]
    win_pct: tuple[float, float, float, float]
    cluster_pct: tuple[float, float, float, float]


_LONG_PERF: Final = (
    _PerfSeed("PUMPING", 23, (23, 22, 21, 20), (50.0,) * 4, (0.0,) * 4),
    _PerfSeed("IGNITE", 96, (96, 94, 91, 88), (52.1, 47.9, 45.1, 43.2), (8.0, 21.0, 30.0, 36.0)),
    _PerfSeed("STEALTH", 164, (164, 161, 158, 153), (53.7, 57.1, 55.7, 54.2),
              (6.0, 18.0, 27.0, 33.0)),
    _PerfSeed("WASHOUT", 34, (34, 33, 31, 28), (47.1, 48.5, 51.6, 50.0), (3.0, 12.0, 19.0, 26.0)),
)  # fmt: skip


def _bonus_hits(seed: CandidateSeed, rules: SqueezeRules) -> tuple[tuple[HitCode, int, float], ...]:
    """F4 / F5 / F6 里与主档位叠加的那一项（代码、得分、判定数值）；没命中的不列。"""
    f4, f5, f6 = rules.factors.f4, rules.factors.f5, rules.factors.f6
    rows: list[tuple[HitCode, int, float]] = []
    if seed.basis_pct is not None and seed.basis_pct <= f4.basis_lte_pct:
        rows.append(("f4.basis", f4.basis_bonus, seed.basis_pct))
    if seed.glb_ls is not None and seed.glb_ls < f5.glb_ls_lt:
        rows.append(("f5.glb_ls", f5.glb_ls_bonus, seed.glb_ls))
    if seed.dd_7d_pct is not None and f6.dd_7d_min_pct <= seed.dd_7d_pct <= f6.dd_7d_max_pct:
        rows.append(("f6.dd_7d", f6.dd_bonus, seed.dd_7d_pct))
    return tuple(rows)


def _main_values(seed: CandidateSeed) -> dict[HitCode, float | None]:
    """各因子主档位的判定数值，写法与候选行里的同名字段一致。"""
    doi = [v for v in (seed.doi_24h_pct, seed.doi_48h_pct) if v is not None]
    has_ls = seed.top_ls is not None and bool(seed.glb_ls)
    return {
        "f2.ratio": None if seed.oi_m is None else round(seed.oi_m / seed.vol_24h_m, 4),
        "f3.doi": max(doi) if doi else None,
        "f4.funding": seed.funding_pct,
        "f5.ls_div": round(seed.top_ls / seed.glb_ls, 3) if has_ls else None,  # type: ignore[operator]
        "f6.max_3d": seed.max_3d_30d_pct,
    }


def trigger_hits(seed: CandidateSeed, rules: SqueezeRules) -> tuple[TriggerHit, ...]:
    """一行候选命中的触发项：叠加项按规则判，主档位取该因子剩下的分，所以逐因子加得回来。"""
    f1 = rules.factors.f1
    interval = next((s.score for s in f1.interval_scores if s.interval_h == seed.fr_int_h), 0)
    bonus = _bonus_hits(seed, rules)
    rows: list[tuple[HitCode, int, float | None]] = [
        ("f1.no_spot", 0 if seed.has_spot else f1.no_spot_score, None),
        ("f1.interval", interval, None if seed.fr_int_h is None else float(seed.fr_int_h)),
    ]
    for code, value in _main_values(seed).items():
        factor = code[:2]
        extra = [row for row in bonus if row[0].startswith(factor)]
        total = seed.factors[int(factor[1]) - 1]
        rows.append((code, total - sum(score for _, score, _ in extra), value))
        rows.extend(extra)
    return tuple(TriggerHit(code=c, score=s, value=v) for c, s, v in rows if s > 0)


def stage_perf(signals: tuple[SignalRow, ...], rules: SqueezeRules) -> tuple[StagePerf, ...]:
    """阶段 × 周期：短周期由样例信号直接数出（都不足 30 条），长周期取种子数字。"""
    windows = rules.signals.windows_h
    rows: list[StagePerf] = []
    for period_d in rules.signals.perf_periods_d:
        seeds = _LONG_PERF if period_d == _LONG_PERIOD_D else _counted(signals, windows)
        rows.extend(
            StagePerf(
                stage_code=seed.stage,
                period_d=period_d,
                rule_version=rules.rule_version,
                n=seed.n,
                by_window=tuple(
                    window_stats(
                        window_h=window_h,
                        filled=seed.filled[i],
                        win_pct=seed.win_pct[i],
                        cluster_pct=seed.cluster_pct[i],
                        scale=_ABS_RET[window_h],
                    )
                    for i, window_h in enumerate(windows)
                ),
            )
            for seed in seeds
        )
    return tuple(rows)


def _counted(signals: tuple[SignalRow, ...], windows: tuple[int, ...]) -> tuple[_PerfSeed, ...]:
    seeds: list[_PerfSeed] = []
    for stage in _STATS_ORDER:
        mine = [s for s in signals if s.stage_code == stage]
        h4, h24, h48, h72 = (
            sum(1 for s in mine if getattr(s.outcomes, f"h{window_h}") is not None)
            for window_h in windows
        )
        if mine:
            seeds.append(_PerfSeed(stage, len(mine), (h4, h24, h48, h72), (50.0,) * 4, (0.0,) * 4))
    return tuple(seeds)
