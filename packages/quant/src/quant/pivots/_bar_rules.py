"""X1–X4：只用主序列（币安永续）的 4H 条。ATR14 含本根，量能基线不含本根，都不含未来。"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from itertools import pairwise
from typing import Final, Literal

from quant.asof import AsOf
from quant.factors.spec import Reason
from quant.factors.windows import wilder_atr
from quant.pivots._verdict import MIN_BASE_SHARE, MIN_COVERAGE, Limits, Sign, Verdict
from quant.series import DAY_MS, OFFICIAL_STEP_MS, Bar

__all__ = ["is_extreme", "long_wick", "new_extreme", "read_bars", "taker_against", "volume_surge"]

_VENUE: Final = "binance"
_MARKET: Final = "perp"
_WARMUP_BARS: Final = 200
"""ATR 的预热根数，固定值：同一个 t 的 ATR 只由数据决定，不随读取长度变。"""
_PCT: Final = 100.0


def read_bars(reader: AsOf, t_ms: int, base_days: int, lookback: int) -> tuple[Bar, ...] | Reason:
    """截至 t 的 4H 条，最后一根收盘恰在 t；覆盖度不足的条剔除（当作缺口）。

    Returns:
        条；或 `no_data`（一根都没有）/ `stale_input`（缺最后一根）/ `low_coverage`（最后一根
        覆盖度不足）。
    """
    count = max(_WARMUP_BARS, base_days * DAY_MS // OFFICIAL_STEP_MS + 1, lookback)
    bars = reader.bars(_VENUE, _MARKET, "4h", t_ms - count * OFFICIAL_STEP_MS, t_ms)
    if not bars:
        return "no_data"
    if bars[-1].close_ms != t_ms:
        return "stale_input"
    if bars[-1].coverage < MIN_COVERAGE:
        return "low_coverage"
    return tuple(bar for bar in bars if bar.coverage >= MIN_COVERAGE)


def is_extreme(bars: Sequence[Bar], kind: Literal["high", "low"], lookback: int) -> bool | None:
    """最后一根的最高（最低）价是否严格越过它前面 `lookback − 1` 根；条不足或不连续为 None。"""
    if lookback < 2:
        raise ValueError(f"lookback 必须至少为 2: {lookback}")
    window = bars[-lookback:]
    if len(window) < lookback or any(a.close_ms != b.open_ms for a, b in pairwise(window)):
        return None
    before, last = window[:-1], window[-1]
    if kind == "high":
        return last.high > max(b.high for b in before)
    return last.low < min(b.low for b in before)


def new_extreme(bars: Sequence[Bar], kind: Literal["high", "low"], lookback: int) -> Verdict:
    """X1 门槛：本根是含它在内 `lookback` 根里的最高（最低）。

    读数是越过前面各根极值的幅度，%；为负表示还差多少。
    """
    hit = is_extreme(bars, kind, lookback)
    if hit is None:
        return Verdict.missing("low_coverage")
    before, last = bars[-lookback:-1], bars[-1]
    if kind == "high":
        return Verdict.known(hit, (last.high / max(b.high for b in before) - 1) * _PCT)
    return Verdict.known(hit, (1 - last.low / min(b.low for b in before)) * _PCT)


def volume_surge(bars: Sequence[Bar], limits: Limits) -> Verdict:
    """X2 放量：本根成交量 ÷ 此前 `base_days` 天 4H 均量 ≥ `vol_rel_gte`；读数是倍数。"""
    last, days = bars[-1], limits.count("base_days")
    base = [b.vol_base for b in bars[:-1] if b.open_ms >= last.open_ms - days * DAY_MS]
    need = limits.option("min_base_share", MIN_BASE_SHARE) * days * DAY_MS / OFFICIAL_STEP_MS
    if not base or len(base) < need:
        return Verdict.missing("short_baseline")
    mean = statistics.fmean(base)
    if mean <= 0:
        return Verdict.missing("zero_dispersion")
    ratio = last.vol_base / mean
    return Verdict.known(ratio >= limits.need("vol_rel_gte"), ratio)


def _atr(bars: Sequence[Bar], period: int) -> float | None:
    """末段连续条上的 Wilder ATR；最多用最近 `_WARMUP_BARS` 根。"""
    recent = [b for b in bars if b.close_ms > bars[-1].close_ms - _WARMUP_BARS * OFFICIAL_STEP_MS]
    start = len(recent) - 1
    while start > 0 and recent[start - 1].close_ms == recent[start].open_ms:
        start -= 1
    return wilder_atr(recent[start:], period)


def long_wick(bars: Sequence[Bar], sign: Sign, limits: Limits) -> Verdict:
    """X3 长影线：上（下）影 ÷ max(实体, `min_body_atr` × ATR) ≥ `wick_body_gte`；读数是倍数。"""
    atr = _atr(bars, limits.count("atr_period"))
    if atr is None:
        return Verdict.missing("low_coverage")
    last = bars[-1]
    upper, lower = max(last.open, last.close), min(last.open, last.close)
    wick = last.high - upper if sign == 1 else lower - last.low
    floor = max(upper - lower, limits.need("min_body_atr") * atr)
    if floor <= 0:
        return Verdict.missing("zero_dispersion")
    return Verdict.known(wick / floor >= limits.need("wick_body_gte"), wick / floor)


def taker_against(bars: Sequence[Bar], sign: Sign, limits: Limits) -> Verdict:
    """X4 主动量反向：高点一侧本根主动净买 < `net_lt`，低点一侧取镜像；读数是净买 BTC。"""
    net = bars[-1].net_base
    if net is None:
        return Verdict.missing("no_data")
    return Verdict.known(sign * net < limits.need("net_lt"), net)
