"""模型输入的准备：5 分钟桶与维持保证金率（规格 7.1）。"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Final

from chain.calc.liq_est.types import Bucket5m, BucketMinute
from chain.domain import DataRes, MktBar1m, MmrTier, OiPoint
from chain.rules import LiqEstRules
from common.logging import get_logger
from contract import CexVenue

__all__ = ["build_buckets", "mmr_by_venue"]

_log = get_logger(__name__)
_MINUTE_MS: Final = 60_000
_HOUR_MS: Final = 60 * _MINUTE_MS

_Oi = tuple[float | None, float | None, DataRes | None]


def build_buckets(
    venue: CexVenue,
    bars: Sequence[MktBar1m],
    marks: Sequence[MktBar1m],
    oi: Sequence[OiPoint],
    *,
    start_ms: int,
    end_ms: int,
    rules: LiqEstRules,
) -> tuple[Bucket5m, ...]:
    """`[start_ms, end_ms)` 内整桶都已走完的 5 分钟桶，升序；没有任何成交条的桶直接缺失。

    OI 优先用桶两端的 5 分钟点；缺了就看该小时两端的 1 小时点，把 ΔOI 按成交量分摊到各桶。分摊要用到
    整小时的数据，所以只用于**整小时都不晚于 `end_ms`** 的历史（冷启动），进行中的小时不分摊。

    Args:
        bars: 该所永续 1 分钟成交条，升序。
        marks: 该所标记价 1 分钟条，升序；没有传空。
        oi: 单边 OI 点，升序；5m 优先，缺口用 1h 点分摊。
        start_ms: 必须按 5 分钟对齐。

    Raises:
        ValueError: `start_ms` 没有对齐。
    """
    step_ms = rules.step_min * _MINUTE_MS
    if start_ms % step_ms:
        raise ValueError(f"start_ms 必须按 {rules.step_min} 分钟对齐: {start_ms}")
    last_ms = end_ms - end_ms % step_ms
    traded = _by_minute(venue, bars, start_ms, last_ms)
    marked = _by_minute(venue, marks, start_ms, last_ms)
    grouped: dict[int, list[MktBar1m]] = {}
    for minute_ms in sorted(traded):
        grouped.setdefault(minute_ms - minute_ms % step_ms, []).append(traded[minute_ms])
    fine = {p.ts_ms: p.oi_base for p in oi if p.venue == venue and p.res == "5m"}
    hourly = {p.ts_ms: p.oi_base for p in oi if p.venue == venue and p.res == "1h"}
    volumes = {at: math.fsum(b.vol_base for b in group) for at, group in grouped.items()}
    shared = _spread_hourly(hourly, volumes, start_ms=start_ms, end_ms=end_ms, step_ms=step_ms)
    out = tuple(
        _bucket(venue, open_ms, group, marked, _oi_at(open_ms, fine, shared, step_ms), step_ms)
        for open_ms, group in sorted(grouped.items())
    )
    _log.debug(
        "liq_est_buckets_built", venue=venue, start_ms=start_ms, end_ms=end_ms, buckets=len(out),
        oi_5m=sum(1 for b in out if b.oi_res == "5m"),
        oi_1h=sum(1 for b in out if b.oi_res == "1h"),
        no_oi=sum(1 for b in out if b.oi_start is None or b.oi_end is None),
    )  # fmt: skip
    return out


def _by_minute(
    venue: CexVenue, bars: Iterable[MktBar1m], start_ms: int, end_ms: int
) -> dict[int, MktBar1m]:
    """窗口内的条按分钟索引；同一分钟重复的只留第一根。"""
    out: dict[int, MktBar1m] = {}
    for bar in bars:
        if bar.venue == venue and start_ms <= bar.open_ms < end_ms:
            out.setdefault(bar.open_ms, bar)
    return out


def _spread_hourly(
    hourly: Mapping[int, float],
    volumes: Mapping[int, float],
    *,
    start_ms: int,
    end_ms: int,
    step_ms: int,
) -> dict[int, tuple[float, float]]:
    """把每个完整小时的 ΔOI 按各桶成交量摊开，返回 桶开盘时刻 → `(桶初 OI, 桶末 OI)`。

    整小时没有成交量时按时间均摊。小时起点早于 `start_ms` 的不算：缺前半段成交量，分摊会失真。
    """
    out: dict[int, tuple[float, float]] = {}
    for hour_ms, begin in hourly.items():
        finish = hourly.get(hour_ms + _HOUR_MS)
        if finish is None or hour_ms < start_ms or hour_ms + _HOUR_MS > end_ms:
            continue
        opens = range(hour_ms, hour_ms + _HOUR_MS, step_ms)
        total = math.fsum(volumes.get(at, 0.0) for at in opens)
        level = begin
        for at in opens:
            share = volumes.get(at, 0.0) / total if total > 0 else step_ms / _HOUR_MS
            after = level + (finish - begin) * share
            out[at] = (level, after)
            level = after
    return out


def _oi_at(
    open_ms: int,
    fine: Mapping[int, float],
    shared: Mapping[int, tuple[float, float]],
    step_ms: int,
) -> _Oi:
    """桶两端的 OI 与粒度。只有一端有 5 分钟点时照实给一端，模型会跳过该桶的开平仓。"""
    first, last = fine.get(open_ms), fine.get(open_ms + step_ms)
    if first is not None and last is not None:
        return first, last, "5m"
    if open_ms in shared:
        return *shared[open_ms], "1h"
    return first, last, None if first is None and last is None else "5m"


def _bucket(
    venue: CexVenue,
    open_ms: int,
    bars: Sequence[MktBar1m],
    marked: Mapping[int, MktBar1m],
    oi: _Oi,
    step_ms: int,
) -> Bucket5m:
    traded = {bar.open_ms: bar for bar in bars}
    # 逐分钟取标记价条，没有的那一分钟用成交条。
    touching = [
        bar
        for at in range(open_ms, open_ms + step_ms, _MINUTE_MS)
        if (bar := marked.get(at) or traded.get(at)) is not None
    ]
    buys = math.fsum(bar.buy_base for bar in bars if bar.buy_base is not None)
    sells = math.fsum(bar.sell_base for bar in bars if bar.sell_base is not None)
    oi_start, oi_end, oi_res = oi
    return Bucket5m(
        venue=venue,
        open_ms=open_ms,
        high=max(bar.high for bar in touching),
        low=min(bar.low for bar in touching),
        oi_start=oi_start,
        oi_end=oi_end,
        oi_res=oi_res,
        taker_buy_share=buys / (buys + sells) if buys + sells > 0 else None,
        minutes=tuple(BucketMinute(bar.typical, bar.vol_base) for bar in bars),
    )


def mmr_by_venue(
    tiers: Sequence[MmrTier], venues: Sequence[CexVenue], rules: LiqEstRules
) -> dict[CexVenue, float]:
    """各场所第 1 档的维持保证金率；档位表里没有的用规则文件的回退值。键的顺序同 `venues`。"""
    first = {
        tier.venue: tier.mmr for tier in sorted(tiers, key=lambda t: t.as_of_ms) if tier.tier == 1
    }
    missing = [venue for venue in venues if venue not in first]
    if missing:
        _log.debug("liq_est_mmr_fallback", venues=missing)
    return {venue: first.get(venue, rules.mmr_fallback[venue].mmr) for venue in venues}
