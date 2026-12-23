"""箱体持续时间的统计与待处理 K 线的定位：range / breakout / wave 三个计算器共用的纯函数。"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from typing import Literal

from contract import DurationStats
from market.calc._lookup import HOUR_MS, PCT
from market.calc.states import ClosedBox
from market.domain_p2 import BarAgg
from market.rules.structure_model import RangeRules

__all__ = ["duration_stats", "first_pending", "hours_between", "median_duration_h"]


def first_pending(bars: Sequence[BarAgg], cursor_ms: int) -> int:
    """`bars`（升序）里第一根 `open_ms > cursor_ms` 的下标；没有则为 `len(bars)`。

    从尾部往前找：每轮通常只多出零到一根新 K 线，不必扫完整段历史。
    """
    index = len(bars)
    while index > 0 and bars[index - 1].open_ms > cursor_ms:
        index -= 1
    return index


def hours_between(start_ms: int, end_ms: int) -> float:
    """`end_ms − start_ms` 折成小时；`end_ms` 早于 `start_ms` 时为 0（契约里的时长不许为负）。"""
    return max(end_ms - start_ms, 0) / HOUR_MS


def median_duration_h(closed: Sequence[ClosedBox], min_samples: int) -> float | None:
    """历史箱体持续时间的中位数，小时；样本少于 `min_samples` 时为 None（不拿小样本下结论）。"""
    if len(closed) < min_samples or not closed:
        return None
    return statistics.median(box.duration_h for box in closed)


def _verdict_kind(vs_med_pct: float, rules: RangeRules) -> Literal["short", "typical", "long"]:
    if vs_med_pct < rules.duration_short_pct:
        return "short"
    return "long" if vs_med_pct > rules.duration_long_pct else "typical"


def duration_stats(
    closed: Sequence[ClosedBox], cur_h: float | None, rules: RangeRules
) -> DurationStats:
    """由已结束的箱体统计持续时间分布，并把当前箱龄 `cur_h` 与中位数对比。

    `vs_med_pct = (cur_h ÷ median_h − 1) × 100`；结论只在有当前箱体且样本数达到
    `duration_min_samples` 时给出：低于 `duration_short_pct` 为 short、高于
    `duration_long_pct` 为 long、其间（含两端）为 typical，文案取 `rules.verdicts`。
    """
    durations = [box.duration_h for box in closed]
    if not durations:
        return DurationStats(
            n=0, cur_h=cur_h, median_h=None, mean_h=None, min_h=None, max_h=None,
            vs_med_pct=None, verdict=None,
        )  # fmt: skip
    median_h = statistics.median(durations)
    vs_med_pct = None if cur_h is None or median_h <= 0 else (cur_h / median_h - 1) * PCT
    enough = len(durations) >= rules.duration_min_samples
    verdict = (
        rules.verdicts[_verdict_kind(vs_med_pct, rules)]
        if vs_med_pct is not None and enough
        else None
    )
    return DurationStats(
        n=len(durations),
        cur_h=cur_h,
        median_h=median_h,
        mean_h=statistics.fmean(durations),
        min_h=min(durations),
        max_h=max(durations),
        vs_med_pct=vs_med_pct,
        verdict=verdict,
    )
