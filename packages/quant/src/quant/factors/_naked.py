"""裸 POC 的查找：成形之后价格再没有回到过的日 / 周级 POC。

结果与「每个周期算 POC，再逐条扫描其后全部 K 线」相同，只是更快：从现在往回走，一路维护
「之后的价格已经扫过的区间」。某个周期的高低范围整个落在已扫过的区间里，它的 POC 必然碰过，
直方图就不必算了——绝大多数周期都是这种情况。
"""

from __future__ import annotations

import math
from bisect import bisect_left
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from quant.factors._profile import build_profile, poc_bin
from quant.series import TF_MS, Bar, Tf, bucket_open

__all__ = ["Period", "covered_share", "naked_pocs", "recent_periods"]

Span = tuple[float, float]


@dataclass(frozen=True, slots=True)
class Period:
    """一个已收完的 UTC 周期 `[start_ms, end_ms)` 与它的价格档宽，美元。"""

    start_ms: int
    end_ms: int
    bin_usd: float


def recent_periods(t_ms: int, tf: Tf, count: int, bin_usd: float) -> tuple[Period, ...]:
    """t 之前最近 `count` 个完整周期，新的在前；t 恰好是周期边界时，刚收完的那个算完整。"""
    end_ms, length = bucket_open(t_ms, tf), TF_MS[tf]
    return tuple(
        Period(end_ms - (k + 1) * length, end_ms - k * length, bin_usd) for k in range(count)
    )


def covered_share(bars: Sequence[Bar], start_ms: int, end_ms: int, tf: Tf) -> float:
    """`bars`（都在窗口内）的实际覆盖占应有条数的比例，0–1。"""
    expected = (end_ms - start_ms) / TF_MS[tf]
    return math.fsum(bar.coverage for bar in bars) / expected


def _swept(spans: tuple[Span, ...], low: float, high: float) -> tuple[Span, ...]:
    """把 `[low, high]` 并进互不相交的闭区间集合。"""
    if any(lo <= low and high <= hi for lo, hi in spans):
        return spans
    apart = tuple(s for s in spans if s[1] < low or s[0] > high)
    joined = [s for s in spans if s[1] >= low and s[0] <= high]
    return (*apart, (min([low, *(s[0] for s in joined)]), max([high, *(s[1] for s in joined)])))


def naked_pocs(
    bars: Sequence[Bar], periods: Sequence[Period], tf: Tf, min_coverage: float
) -> Iterator[float]:
    """逐个给出裸 POC 的价格（档下沿，美元），按周期结束时刻从新到旧。

    POC 是一个价格档：其后任何一根条的 `[low, high]` 与 `[poc, poc + 档宽)` 相交就算碰过。
    自身覆盖度低于 `min_coverage` 的周期不当候选（分布不可信），但它的价格照样能「碰」更早的 POC。

    Args:
        bars: 从最早一个周期起到 t 的 `tf` 条，升序。
        periods: 候选周期，顺序不限。
    """
    opens = [bar.open_ms for bar in bars]
    spans: tuple[Span, ...] = ()
    done = len(bars)
    for period in sorted(periods, key=lambda p: (-p.end_ms, -p.start_ms)):
        begin, end = bisect_left(opens, period.start_ms), bisect_left(opens, period.end_ms)
        for bar in bars[end:done]:
            spans = _swept(spans, bar.low, bar.high)
        done = min(done, end)
        own = bars[begin:end]
        if covered_share(own, period.start_ms, period.end_ms, tf) < min_coverage:
            continue
        low, high = min(bar.low for bar in own), max(bar.high for bar in own)
        if any(lo <= low and high <= hi for lo, hi in spans):
            continue
        hist = build_profile(own, period.bin_usd)
        if not hist:
            continue
        poc = poc_bin(hist) * period.bin_usd
        if not any(lo < poc + period.bin_usd and hi >= poc for lo, hi in spans):
            yield poc
