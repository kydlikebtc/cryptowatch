"""X7（OI 骤降）与 X12（强平放量）：面板里没有同口径的因子，直接按 OI 与强平序列算。"""

from __future__ import annotations

import math
import statistics
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from quant.asof import AsOf
from quant.factors.spec import Reason
from quant.norm import pctile_rank
from quant.pivots._verdict import MIN_BASE_SHARE, MIN_COVERAGE, Limits, Sign, Verdict
from quant.series import DAY_MS, HOUR_MS, MINUTE_MS, OFFICIAL_STEP_MS, official_grid

__all__ = ["liquidation_burst", "oi_drop"]

_OI_METRIC: Final = "oi_base:bybit"
"""OI 只用 Bybit 单所，与面板的 OI 因子同口径（规格 3.3 的表注）。"""
_OI_TOL_MIN: Final = 10
"""某时刻的 OI 读数最多往前找这么多分钟（与 `P_oi_chg_4h` 的 `tol_min` 相同）。"""
_LIQ_VENUES: Final = ("binance", "bybit")
_MIN_LIQ_BASE_DAYS: Final = 3
"""强平基线至少要有这么多天的完整分钟（与 `V_liq_burst` 相同）。"""
_PCT: Final = 100.0


@dataclass(frozen=True, slots=True)
class _Track:
    """按可得时刻升序的 OI 读数。"""

    at: tuple[int, ...]
    values: tuple[float, ...]

    def reading(self, t_ms: int, tol_ms: int) -> float | None:
        """`(t − tol, t]` 内最新的读数；只往前找。"""
        i = bisect_right(self.at, t_ms) - 1
        return self.values[i] if i >= 0 and self.at[i] > t_ms - tol_ms else None


def _oi_track(reader: AsOf, start_ms: int, t_ms: int) -> _Track:
    kept = [
        (p.avail_ms, p.value)
        for p in reader.points(_OI_METRIC, start_ms, t_ms)
        if p.value is not None and p.value > 0
    ]
    return _Track(tuple(at for at, _ in kept), tuple(value for _, value in kept))


def _drop(track: _Track, t_ms: int, span_ms: int, tol_ms: int) -> float | None:
    """`span_ms` 内的降幅，小数：跌为正、涨为负；两端缺一为 None。"""
    now, past = track.reading(t_ms, tol_ms), track.reading(t_ms - span_ms, tol_ms)
    return None if now is None or past is None else 1 - now / past


def _gap_reason(track: _Track, t_ms: int, tol_ms: int) -> Reason:
    if not track.at:
        return "no_data"
    return "stale_input" if track.reading(t_ms, tol_ms) is None else "low_coverage"


def oi_drop(reader: AsOf, t_ms: int, limits: Limits) -> Verdict:
    """X7（两侧相同）：OI 近 `change_h` 小时的降幅排在近 `base_days` 天的 `pctile_gte` 分位以上。

    基线是窗口内每个正式格的同长变化（涨记为负的降幅），不含当前这一格；此外当前确实要在下降，
    「涨得比平时慢」不算骤降。读数是分位 0–100。
    """
    span_ms = limits.count("change_h") * HOUR_MS
    base_ms = limits.count("base_days") * DAY_MS
    tol_ms = round(limits.option("tol_min", _OI_TOL_MIN) * MINUTE_MS)
    track = _oi_track(reader, t_ms - base_ms - span_ms - tol_ms, t_ms)
    current = _drop(track, t_ms, span_ms, tol_ms)
    if current is None:
        return Verdict.missing(_gap_reason(track, t_ms, tol_ms))
    cells = official_grid(t_ms - base_ms, t_ms - 1)
    drops = [d for at in cells if (d := _drop(track, at, span_ms, tol_ms)) is not None]
    need = limits.option("min_base_share", MIN_BASE_SHARE) * base_ms / OFFICIAL_STEP_MS
    rank = pctile_rank(current, drops) if len(drops) >= need else None
    if rank is None:
        return Verdict.missing("short_baseline")
    return Verdict.known(current > 0 and rank * _PCT >= limits.need("pctile_gte"), rank * _PCT)


@dataclass(frozen=True, slots=True)
class _LiqMinutes:
    """各所都有数据的分钟：分钟末 → （多头被强平, 空头被强平），美元。"""

    by_minute: Mapping[int, tuple[float, float]]
    any_missing_side: bool


def _liq_minutes(reader: AsOf, start_ms: int, t_ms: int) -> _LiqMinutes:
    def side(name: str, venue: str) -> dict[int, float]:
        points = reader.points(f"liq_{name}_usd:{venue}", start_ms, t_ms)
        return {p.avail_ms: p.value for p in points if p.value is not None}

    longs = [side("long", venue) for venue in _LIQ_VENUES]
    shorts = [side("short", venue) for venue in _LIQ_VENUES]
    every = [*longs, *shorts]
    shared = sorted(set(every[0]).intersection(*every[1:]))
    return _LiqMinutes(
        {at: (math.fsum(s[at] for s in longs), math.fsum(s[at] for s in shorts)) for at in shared},
        not all(every),
    )


def _total(pairs: Sequence[tuple[float, float]]) -> float:
    return math.fsum(value for pair in pairs for value in pair)


def liquidation_burst(reader: AsOf, t_ms: int, sign: Sign, limits: Limits) -> Verdict:
    """X12：近 `window_h` 小时强平额 ≥ `burst_gte` × 此前 `base_days` 天同长窗口均值，且高点一侧
    空头（低点一侧多头）强平占比 ≥ `side_share_gte`；读数是倍数。

    某一分钟要各所多空都有点才算有值；均值按有值分钟折算成同长窗口，停机的分钟不会把它拉低。
    推送是抽样快照，金额是下限估计。
    """
    window_min = limits.count("window_h") * HOUR_MS // MINUTE_MS
    split_ms = t_ms - window_min * MINUTE_MS
    found = _liq_minutes(reader, split_ms - limits.count("base_days") * DAY_MS, t_ms)
    recent = [pair for at, pair in found.by_minute.items() if at > split_ms]
    base = [pair for at, pair in found.by_minute.items() if at <= split_ms]
    if len(recent) < limits.option("min_coverage", MIN_COVERAGE) * window_min:
        return Verdict.missing("no_data" if found.any_missing_side else "low_coverage")
    if len(base) < limits.option("min_base_days", _MIN_LIQ_BASE_DAYS) * DAY_MS / MINUTE_MS:
        return Verdict.missing("short_baseline")
    mean = statistics.fmean(long + short for long, short in base) * window_min
    if mean <= 0:
        return Verdict.missing("zero_dispersion")
    total = _total(recent)
    against = math.fsum(short if sign == 1 else long for long, short in recent)
    one_sided = total > 0 and against / total >= limits.need("side_share_gte")
    return Verdict.known(one_sided and total / mean >= limits.need("burst_gte"), total / mean)
