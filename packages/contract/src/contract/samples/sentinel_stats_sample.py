"""P4 样例：sentinel_stats 块。覆盖三种样本分级、线上与回放、有方向与无方向（数字虚构）。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final

from contract.range import Dir3
from contract.samples.structure_data import SENTINEL_RULE_VERSION
from contract.sentinel_stats import (
    BaselineRow,
    SentinelStatsBlock,
    StatsPeriod,
    StatsRow,
    StatsSource,
    WindowStats,
    sample_tag_of,
)
from contract.sentinels import Severity

OUTCOME_RULE_VERSION: Final = "outcomes-v1"
WINDOWS_H: Final = (1, 4, 24, 72)
_Z95: Final = 1.959964
_ABS_RET: Final = {1: 0.34, 4: 0.71, 24: 1.86, 72: 3.42}
"""各窗口的平均 |收益|，也是样例里其余幅度的比例尺。"""
_BaselineKey = tuple[StatsSource, StatsPeriod]
_BASELINE: Final[dict[_BaselineKey, tuple[tuple[int, float, float], ...]]] = {
    ("live", "30d"): (
        (180, 51.7, 0.01), (180, 52.2, 0.05), (174, 54.0, 0.28), (162, 56.8, 0.83),
    ),
    ("live", "all"): (
        (378, 50.3, 0.0), (378, 50.8, 0.01), (372, 48.9, -0.09), (360, 47.5, -0.31),
    ),
    ("replay", "all"): (
        (4_386, 50.6, 0.01), (4_386, 51.1, 0.04), (4_380, 52.3, 0.22), (4_368, 53.7, 0.64),
    ),
}  # fmt: skip
"""（来源，周期）→ 各窗口的（n，上涨占比，平均收益）；回放样本只与它自己那段历史的基准比。"""


@dataclass(frozen=True, slots=True)
class StatsSeed:
    rule_id: str
    dir: Dir3
    severity: Severity
    source: StatsSource
    period: StatsPeriod
    n: int
    filled: tuple[int, int, int, int]
    win_pct: tuple[float, float, float, float] = (50.0, 50.0, 50.0, 50.0)
    cluster_pct: tuple[float, float, float, float] = (0.0, 6.0, 22.0, 48.0)


_SEEDS: Final = (
    StatsSeed("cvd_divergence", -1, "warn", "replay", "all", 412, (412, 412, 412, 409),
          (51.2, 53.6, 55.1, 52.8)),
    StatsSeed("price_spike", -1, "warn", "live", "all", 168, (168, 168, 164, 151),
          (48.8, 52.4, 57.3, 54.3), (4.0, 15.0, 41.0, 66.0)),
    StatsSeed("box_breakout", 1, "warn", "replay", "all", 139, (139, 139, 139, 138),
          (54.7, 56.1, 58.3, 55.8)),
    StatsSeed("price_spike", -1, "warn", "live", "30d", 64, (64, 64, 64, 58),
          (46.9, 51.6, 57.8, 53.4), (5.0, 17.0, 44.0, 69.0)),
    StatsSeed("wave_phase", 0, "info", "live", "30d", 47, (47, 46, 41, 33)),
    StatsSeed("box_breakout", 1, "warn", "live", "all", 34, (34, 34, 33, 29),
          (52.9, 55.9, 60.6, 50.0)),
    StatsSeed("box_breakout", 1, "warn", "live", "30d", 12, (12, 12, 11, 8)),
    StatsSeed("cvd_divergence", -1, "warn", "live", "30d", 1, (1, 0, 0, 0)),
)  # fmt: skip


def _wilson_pct(win_pct: float, n: int) -> tuple[float, float]:
    """Wilson 95% 区间（百分数），按互不重叠的样本数算。"""
    p, z2 = win_pct / 100, _Z95**2
    center = (p + z2 / (2 * n)) / (1 + z2 / n)
    half = _Z95 * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / (1 + z2 / n)
    return round((center - half) * 100, 1), round((center + half) * 100, 1)


def window_stats(
    *,
    window_h: int,
    filled: int,
    win_pct: float,
    cluster_pct: float,
    scale: float,
    directed: bool = True,
    base_avg: float | None = None,
) -> WindowStats:
    """由胜率与聚簇占比推出一个窗口的全部数字；`scale` 是平均 |收益|，`base_avg` 是顺向基准。

    样本不足时只给样本数；`directed=False` 时没有胜率与顺向收益；`base_avg` 为空时没有相对基准的差。
    """
    tag = sample_tag_of(filled)
    if tag == "insufficient":
        return WindowStats(
            window_h=window_h, filled=filled, n_eff=None, sample_tag=tag, win_rate_pct=None,
            ci_low_pct=None, ci_high_pct=None, avg_ret_pct=None, med_ret_pct=None,
            avg_mfe_pct=None, avg_mae_pct=None, avg_abs_ret_pct=None, edge_pct=None,
            cluster_share_pct=None,
        )  # fmt: skip
    n_eff = max(1, round(filled * (1 - cluster_pct / 100)))
    low, high = _wilson_pct(win_pct, n_eff)
    avg = round((win_pct - 50) / 50 * scale, 2)
    return WindowStats(
        window_h=window_h,
        filled=filled,
        n_eff=n_eff,
        sample_tag=tag,
        win_rate_pct=win_pct if directed else None,
        ci_low_pct=low if directed else None,
        ci_high_pct=high if directed else None,
        avg_ret_pct=avg if directed else None,
        med_ret_pct=round(avg * 0.6, 2) if directed else None,
        avg_mfe_pct=round(scale * 1.1, 2),
        avg_mae_pct=round(-scale * 0.95, 2),
        avg_abs_ret_pct=scale,
        edge_pct=round(avg - base_avg, 2) if directed and base_avg is not None else None,
        cluster_share_pct=cluster_pct,
    )


def _window(seed: StatsSeed, index: int, base_avg: float) -> WindowStats:
    window_h = WINDOWS_H[index]
    return window_stats(
        window_h=window_h,
        filled=seed.filled[index],
        win_pct=seed.win_pct[index],
        cluster_pct=seed.cluster_pct[index],
        scale=_ABS_RET[window_h],
        directed=seed.dir != 0,
        base_avg=seed.dir * base_avg,
    )


def _row(seed: StatsSeed, rule_version: str) -> StatsRow:
    base = _BASELINE[(seed.source, seed.period)]
    return StatsRow(
        rule_id=seed.rule_id,
        rule_version=rule_version,
        dir=seed.dir,
        severity=seed.severity,
        source=seed.source,
        period=seed.period,
        n=seed.n,
        by_window=tuple(_window(seed, i, base[i][2]) for i in range(len(WINDOWS_H))),
    )


def stats_block(seeds: tuple[StatsSeed, ...], sentinel_rule_version: str) -> SentinelStatsBlock:
    """由种子组装一个事后表现块；线上基准取同一段行情，所以两个服务的块线上基准相同。

    没有回放样本的块不给回放基准。
    """
    sources = {"live", *(seed.source for seed in seeds)}
    return SentinelStatsBlock(
        rule_version=OUTCOME_RULE_VERSION,
        windows_h=WINDOWS_H,
        baseline=tuple(
            BaselineRow(
                period=period,
                window_h=window_h,
                n=n,
                up_share_pct=up,
                avg_ret_pct=avg,
                avg_abs_ret_pct=_ABS_RET[window_h],
                source=source,
            )
            for (source, period), cells in _BASELINE.items()
            if source in sources
            for window_h, (n, up, avg) in zip(WINDOWS_H, cells, strict=True)
        ),
        rows=tuple(_row(seed, sentinel_rule_version) for seed in seeds),
    )


def build_sentinel_stats_block() -> SentinelStatsBlock:
    """样例 sentinel_stats 块 payload。"""
    return stats_block(_SEEDS, SENTINEL_RULE_VERSION)
