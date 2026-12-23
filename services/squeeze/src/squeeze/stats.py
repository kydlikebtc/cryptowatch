"""阶段统计（规格 4.3）：按阶段汇总信号数与 24h 归因。纯函数。

24h 胜率 = 已回填 24h 的信号里 ret_24h > 0 的占比（等于 0 不算赢）。
"""

from __future__ import annotations

from collections.abc import Sequence
from statistics import fmean
from typing import Final

from contract import SqueezeRules, StageCode, StageStat
from squeeze.storage import StoredSignal

_STATS_WINDOW_H: Final = 24  # 契约 StageStat 的字段固定是 24h 口径
_PCT_DIGITS: Final = 2
_RATE_DIGITS: Final = 1


def _stat(stage_code: StageCode, signals: Sequence[StoredSignal]) -> StageStat:
    filled = [o for s in signals if (o := s.outcome(_STATS_WINDOW_H)) is not None]
    if not filled:
        return StageStat(
            stage_code=stage_code,
            count=len(signals),
            win_rate_24h_pct=None,
            avg_ret_24h_pct=None,
            avg_mfe_24h_pct=None,
            avg_mae_24h_pct=None,
            sample_24h=0,
        )
    wins = sum(1 for o in filled if o.ret_pct > 0)
    return StageStat(
        stage_code=stage_code,
        count=len(signals),
        win_rate_24h_pct=round(wins / len(filled) * 100, _RATE_DIGITS),
        avg_ret_24h_pct=round(fmean(o.ret_pct for o in filled), _PCT_DIGITS),
        avg_mfe_24h_pct=round(fmean(o.mfe_pct for o in filled), _PCT_DIGITS),
        avg_mae_24h_pct=round(fmean(o.mae_pct for o in filled), _PCT_DIGITS),
        sample_24h=len(filled),
    )


def stage_stats(signals: Sequence[StoredSignal], rules: SqueezeRules) -> tuple[StageStat, ...]:
    """每个阶段一行，顺序同规则里的 `stages`；调用方负责只传统计期内的信号。"""
    return tuple(
        _stat(meta.code, [s for s in signals if s.stage_code == meta.code]) for meta in rules.stages
    )
