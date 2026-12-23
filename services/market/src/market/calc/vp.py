"""成交量分布计算器（规格 3.3）：三线、裸 POC → `StructureBlock`。"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from common.logging import get_logger
from contract import NakedPoc, StructureBlock, VaRel, VpLevels, VpPair, VpPeriod, VpSet
from market.calc._periods import DAY_MS, MINUTE_MS, Period, recent_periods
from market.calc._vp_profile import build_histogram, poc_bin, value_area
from market.calc.types import StructureInputs
from market.domain import Bar1m
from market.rules.model import VpPeriodRule, VpRules

__all__ = ["build_structure_block", "vp_levels"]

_log = get_logger(__name__)

_PERIOD_ORDER: Final[tuple[VpPeriod, ...]] = ("month", "week", "day")


@dataclass(frozen=True, slots=True)
class _DayBucket:
    """一个 UTC 自然日里全部参与场所的已收盘 1m 条。"""

    bars: tuple[Bar1m, ...]
    counts: Mapping[str, int]
    low: float
    high: float


def _va_rel(price: float | None, val: float, vah: float) -> VaRel | None:
    if price is None:
        return None
    if price > vah:
        return "above"
    return "below" if price < val else "inside"


def _levels(
    bars: Iterable[Bar1m], bin_usd: float, value_area_pct: float, price: float | None
) -> VpLevels | None:
    hist = build_histogram(bars, bin_usd)
    volume = math.fsum(hist.values())
    if volume <= 0:
        return None
    poc = poc_bin(hist)
    lo, hi = value_area(hist, poc, value_area_pct)
    if lo <= 0:
        # 价值区下沿落在 0 价位的档：档宽相对价格太大（规则配置不当），契约不允许 0 价位。
        _log.warning("vp_bin_too_wide", bin_usd=bin_usd, poc_bin=poc, val_bin=lo)
        return None
    val, vah = lo * bin_usd, (hi + 1) * bin_usd
    return VpLevels(
        val=val,
        poc=poc * bin_usd,
        vah=vah,
        bin_usd=bin_usd,
        volume_btc=volume,
        va_rel=_va_rel(price, val, vah),
    )


def vp_levels(
    bars: Sequence[Bar1m], bin_usd: float, value_area_pct: float, price: float | None
) -> VpLevels | None:
    """由一组 1m 条（可来自多个场所，顺序不限）算成交量分布三线。

    每根条的 `vol_base` 均匀摊到它 `[low, high]` 覆盖的价格档（档 = `floor(p ÷ bin_usd)`，
    low == high 时全部记入那一档）。POC = 成交量最大的档（并列取最接近分布中心的，再并列取低的）；
    价值区从 POC 向两侧扩展，每次并入相邻两档中成交量较大的一侧，直到累计 ≥ `value_area_pct`%。
    `val` / `poc` 取档下沿价，`vah` 取档上沿价。`bars` 为空或总成交量为 0 时返回 None。
    """
    return _levels(bars, bin_usd, value_area_pct, price)


def _group_by_day(
    bars_by_venue: Mapping[str, Sequence[Bar1m]], venues: Sequence[str], now_ms: int
) -> dict[int, _DayBucket]:
    """把参与场所的已收盘条（`open_ms + 1 分钟 ≤ now_ms`）按 UTC 日序号分组。"""
    grouped: dict[int, list[Bar1m]] = {}
    counts: dict[int, dict[str, int]] = {}
    last_open = now_ms - MINUTE_MS
    for venue in venues:
        for bar in bars_by_venue[venue]:
            if bar.open_ms > last_open:
                continue
            day = bar.open_ms // DAY_MS
            grouped.setdefault(day, []).append(bar)
            per_venue = counts.setdefault(day, {})
            per_venue[venue] = per_venue.get(venue, 0) + 1
    return {
        day: _DayBucket(
            bars=tuple(day_bars),
            counts=counts[day],
            low=min(b.low for b in day_bars),
            high=max(b.high for b in day_bars),
        )
        for day, day_bars in grouped.items()
    }


def _days_of(period: Period, days: Mapping[int, _DayBucket]) -> list[_DayBucket]:
    indexes = range(period.start_ms // DAY_MS, period.end_ms // DAY_MS)
    return [days[d] for d in indexes if d in days]


def _is_covered(
    period: Period,
    buckets: Sequence[_DayBucket],
    venues: Sequence[str],
    now_ms: int,
    min_coverage: float,
) -> bool:
    """周期内每个参与场所的条数都达到应有条数的 `min_coverage`。"""
    expected = (min(period.end_ms, now_ms) - period.start_ms) // MINUTE_MS
    if expected <= 0 or not venues:
        return False
    need = expected * min_coverage
    return all(sum(b.counts.get(venue, 0) for b in buckets) >= need for venue in venues)


def _is_touched(poc: float, bin_usd: float, after_day: int, days: Mapping[int, _DayBucket]) -> bool:
    """`after_day`（含）之后是否有任何一根条的 `[low, high]` 与 POC 档 `[poc, poc + bin_usd)` 相交。

    POC 是一个价格档而不是档下沿那一个点：价格回到档内任何位置都算触及（从上方回来没打到
    下沿也算）。先用整日的高低价做粗筛，再逐条精确判断，结果与逐条扫描一致。
    """
    upper = poc + bin_usd
    for day, bucket in days.items():
        if day < after_day or not (bucket.low < upper and bucket.high >= poc):
            continue
        if any(bar.low < upper and bar.high >= poc for bar in bucket.bars):
            return True
    return False


def _period_levels(
    kind: VpPeriod,
    days: Mapping[int, _DayBucket],
    venues: Sequence[str],
    inputs_price: float | None,
    now_ms: int,
    rules: VpRules,
) -> tuple[VpLevels | None, ...]:
    """当前周期与回看范围内各历史周期的三线，下标即 `age_periods`；不完整的为 None。"""
    rule: VpPeriodRule = getattr(rules, kind)
    out: list[VpLevels | None] = []
    for period in recent_periods(kind, now_ms, rule.naked_lookback):
        buckets = _days_of(period, days)
        if not _is_covered(period, buckets, venues, now_ms, rules.min_period_coverage):
            out.append(None)
            continue
        bars = (bar for bucket in buckets for bar in bucket.bars)
        out.append(_levels(bars, rule.bin_usd, rules.value_area_pct, inputs_price))
    return tuple(out)


def _naked_pocs(
    kind: VpPeriod,
    levels: Sequence[VpLevels | None],
    days: Mapping[int, _DayBucket],
    now_ms: int,
) -> tuple[NakedPoc, ...]:
    periods = recent_periods(kind, now_ms, len(levels) - 1)
    return tuple(
        NakedPoc(period=kind, period_start_ms=period.start_ms, price=lv.poc, age_periods=age)
        for age, (period, lv) in enumerate(zip(periods, levels, strict=True))
        if age >= 1
        and lv is not None
        and not _is_touched(lv.poc, lv.bin_usd, period.end_ms // DAY_MS, days)
    )


def build_structure_block(inputs: StructureInputs, now_ms: int, rules: VpRules) -> StructureBlock:
    """月 / 周 / 日各算当前周期（起点到 `now_ms`）与上一个完整周期，并找出裸 POC。

    - 周期按 UTC 切分：日 = 自然日，周 = 周一 00:00 起，月 = 每月 1 日 00:00 起。
    - 合成成交量 = `rules.venues` 里有数据的场所的 1m 条合并；用到的场所写进 `venues_used`。
    - 某个周期内任一参与场所的 1m 条数不到应有条数的 `min_period_coverage`，该周期为 null。
    - 裸 POC：回看每种周期最近 `naked_lookback` 个**完整**历史周期，取其 POC；若该周期结束后
      没有任何 1m 条的 `[low, high]` 与 POC 档 `[poc, poc + bin_usd)` 相交，则为裸 POC。
      `age_periods`：上一个完整周期为 1。
      排序：month → week → day，再按 `age_periods` 升序。
    """
    venues = tuple(v for v in rules.venues if inputs.bars_by_venue.get(v))
    days = _group_by_day(inputs.bars_by_venue, venues, now_ms)
    pairs: dict[str, VpPair] = {}
    naked: tuple[NakedPoc, ...] = ()
    for kind in _PERIOD_ORDER:
        levels = _period_levels(kind, days, venues, inputs.price, now_ms, rules)
        pairs[kind] = VpPair(cur=levels[0], prev=levels[1])
        naked += _naked_pocs(kind, levels, days, now_ms)
    _log.info(
        "structure_built",
        venues_used=list(venues),
        days=len(days),
        bars=sum(len(b.bars) for b in days.values()),
        null_periods=[
            f"{kind}.{which}"
            for kind in _PERIOD_ORDER
            for which in ("cur", "prev")
            if getattr(pairs[kind], which) is None
        ],
        naked_pocs=len(naked),
    )
    return StructureBlock(
        vp=VpSet(month=pairs["month"], week=pairs["week"], day=pairs["day"]),
        naked_pocs=naked,
        venues_used=venues,
    )
