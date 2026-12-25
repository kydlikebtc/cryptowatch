"""小时聚合（规格 6.1）。"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from typing import Final

from chain.calc.cex.types import CexHour, CostZone
from chain.calc.mathx import weighted_mean, weighted_quantile
from chain.domain import DataRes, MktBar1m, OiPoint, TakerPoint
from chain.rules import CexRules
from common.logging import get_logger
from contract import CexVenue

__all__ = ["aggregate_hours", "settled_taker"]

_log = get_logger(__name__)
_MINUTE_MS: Final = 60_000
_MINUTES: Final = 60
_HOUR_MS: Final = _MINUTES * _MINUTE_MS
_PCT: Final = 100.0
_SETTLED_SHARE: Final = 0.99
"""官方 1 小时值的买卖合计至少要有 K 线成交量的这么多，才算收全了。"""


def aggregate_hours(
    venue: CexVenue,
    bars: Sequence[MktBar1m],
    oi: Sequence[OiPoint],
    taker: Sequence[TakerPoint],
    *,
    start_ms: int,
    end_ms: int,
    rules: CexRules,
) -> tuple[CexHour, ...]:
    """把 `[start_ms, end_ms)` 切成 UTC 整点小时，按时间升序输出。

    只输出**整小时都不晚于 `end_ms`** 的小时；没有任何 1 分钟条的小时直接缺失（不补）。
    成本区取小时内各 1 分钟条的典型价，以主动买量 / 主动卖量 / 成交量为权重求
    `cost.lo_pct` / `cost.hi_pct` 加权分位与加权均值。

    整点 OI 优先取不晚于该整点的点（容差内最近的一个），期初没有时才用整点之后的；期末只认不晚于
    收盘时刻的点，所以一个小时的结果不会随之后到达的数据改变。

    净量（`cvd_base`）按这个次序取：60 分钟都有买卖量用自己的成交流；缺任何一分钟就用官方 1 小时值；
    没有官方值（Bybit，或 OKX 还没公布）才在 `cvd_min_minutes` 分钟以上时用残缺的成交流。
    断流多半发生在行情最急的时候，缺两三分钟就可能连正负号都反过来；60 分钟齐全时两者只差舍入。

    Args:
        bars: 该所永续 1 分钟条，升序；窗口外的忽略。
        oi: 该所单边 OI 点（5m 与 1h 可以混在一起），升序；同一时刻两种粒度都有时用 5m。
        taker: 1 小时主动买卖量（只有 OKX 有），升序；没有传空。
        start_ms, end_ms: 起点必须是整点；`end_ms` 可以不是。

    Raises:
        ValueError: `start_ms` 不是整点。
    """
    if start_ms % _HOUR_MS:
        raise ValueError(f"start_ms 必须是整点: {start_ms}")
    last_ms = end_ms - end_ms % _HOUR_MS
    grouped = _bars_by_hour(venue, bars, start_ms, last_ms)
    points = _oi_by_ts(venue, oi)
    taker_net = {
        p.ts_ms: p.buy_base - p.sell_base for p in taker if p.venue == venue and p.res == "1h"
    }
    tolerance_ms = rules.hours.oi_tolerance_min * _MINUTE_MS
    hours: list[CexHour] = []
    for open_ms in sorted(grouped):
        ends = _oi_ends(points, open_ms, tolerance_ms)
        hours.append(_hour(venue, open_ms, grouped[open_ms], ends, taker_net.get(open_ms), rules))
    expected = max(0, (last_ms - start_ms) // _HOUR_MS)
    _log.debug(
        "cex_hours_aggregated", venue=venue, start_ms=start_ms, end_ms=end_ms, hours=len(hours),
        missing_hours=expected - len(hours), no_oi=sum(1 for h in hours if h.d_oi is None),
        no_cvd=sum(1 for h in hours if h.cvd_base is None),
        official_net=sum(1 for at, g in grouped.items() if _uses_official(g, taker_net.get(at))),
    )  # fmt: skip
    return tuple(hours)


def settled_taker(bars: Iterable[MktBar1m], taker: Iterable[TakerPoint]) -> tuple[TakerPoint, ...]:
    """去掉还没收全的官方 1 小时值：买卖合计明显少于这一小时已收到的 K 线成交量。

    交易所会先挂出半截数，过一阵才补全（OKX 实测有一次到整点后 18 分钟）；拿它算净量，
    正负号都可能是反的。K 线自己缺了分钟时按已有的比，只会更宽松；一根都没有就无从判断，原样留下。
    """
    volume: dict[tuple[str, int], float] = {}
    for bar in bars:
        key = (bar.venue, bar.open_ms - bar.open_ms % _HOUR_MS)
        volume[key] = volume.get(key, 0.0) + bar.vol_base
    return tuple(
        p
        for p in taker
        if p.res != "1h"
        or p.buy_base + p.sell_base >= volume.get((p.venue, p.ts_ms), 0.0) * _SETTLED_SHARE
    )


def _bars_by_hour(
    venue: CexVenue, bars: Iterable[MktBar1m], start_ms: int, end_ms: int
) -> dict[int, list[MktBar1m]]:
    """窗口内的条按整点分组；同一分钟重复的条只留第一根。"""
    grouped: dict[int, list[MktBar1m]] = {}
    for bar in bars:
        if bar.venue != venue or not start_ms <= bar.open_ms < end_ms:
            continue
        group = grouped.setdefault(bar.open_ms - bar.open_ms % _HOUR_MS, [])
        if not group or group[-1].open_ms < bar.open_ms:
            group.append(bar)
    return grouped


def _oi_by_ts(venue: CexVenue, oi: Iterable[OiPoint]) -> dict[int, OiPoint]:
    """时刻 → OI 点；同一时刻 5m 优先于 1h。"""
    points: dict[int, OiPoint] = {}
    for point in oi:
        if point.venue != venue:
            continue
        known = points.get(point.ts_ms)
        if known is None or (known.res == "1h" and point.res == "5m"):
            points[point.ts_ms] = point
    return points


def _oi_ends(
    points: dict[int, OiPoint], open_ms: int, tolerance_ms: int
) -> tuple[OiPoint | None, OiPoint | None]:
    """一个小时的期初与期末 OI 点（取法见 `aggregate_hours`）。"""
    first = _at_or_before(points, open_ms, tolerance_ms) or _after(points, open_ms, tolerance_ms)
    return first, _at_or_before(points, open_ms + _HOUR_MS, tolerance_ms)


def _at_or_before(points: dict[int, OiPoint], ts_ms: int, tolerance_ms: int) -> OiPoint | None:
    """不晚于 `ts_ms`、容差内最近的点。"""
    for back in range(0, tolerance_ms + 1, _MINUTE_MS):
        if (point := points.get(ts_ms - back)) is not None:
            return point
    return None


def _after(points: dict[int, OiPoint], ts_ms: int, tolerance_ms: int) -> OiPoint | None:
    """晚于 `ts_ms`、容差内最近的点。"""
    for ahead in range(_MINUTE_MS, tolerance_ms + 1, _MINUTE_MS):
        if (point := points.get(ts_ms + ahead)) is not None:
            return point
    return None


def _oi_res(first: OiPoint | None, last: OiPoint | None) -> DataRes | None:
    """两端里较粗的粒度；两端都没有为 None。"""
    present = {point.res for point in (first, last) if point is not None}
    if not present:
        return None
    return "1h" if "1h" in present else "5m"


def _zone(pairs: Sequence[tuple[float, float]], rules: CexRules) -> CostZone | None:
    """`(典型价, 权重)` 的估算成本区；权重合计为 0 时为 None。"""
    lo = weighted_quantile(pairs, rules.cost.lo_pct / _PCT)
    mid = weighted_mean(pairs)
    hi = weighted_quantile(pairs, rules.cost.hi_pct / _PCT)
    if lo is None or mid is None or hi is None:
        return None
    return CostZone(lo, mid, hi)


def _flow_nets(bars: Sequence[MktBar1m]) -> list[float]:
    """带买卖量的各分钟净量；长度就是成交流的有效分钟数。"""
    return [bar.net_base for bar in bars if bar.net_base is not None]


def _uses_official(bars: Sequence[MktBar1m], taker_net: float | None) -> bool:
    """这个小时的净量是不是取官方 1 小时值。"""
    return taker_net is not None and len(_flow_nets(bars)) < _MINUTES


def _hour(
    venue: CexVenue,
    open_ms: int,
    bars: Sequence[MktBar1m],
    oi: tuple[OiPoint | None, OiPoint | None],
    taker_net: float | None,
    rules: CexRules,
) -> CexHour:
    volume = math.fsum(bar.vol_base for bar in bars)
    traded = [(bar.typical, bar.vol_base) for bar in bars]
    nets = _flow_nets(bars)
    has_flow = len(nets) >= rules.hours.cvd_min_minutes
    flow_net = math.fsum(nets) if has_flow else None
    buys = [(bar.typical, bar.buy_base) for bar in bars if bar.buy_base is not None]
    sells = [(bar.typical, bar.sell_base) for bar in bars if bar.sell_base is not None]
    vwap = weighted_mean(traded)
    first, last = oi
    return CexHour(
        venue=venue,
        open_ms=open_ms,
        open=bars[0].open,
        high=max(bar.high for bar in bars),
        low=min(bar.low for bar in bars),
        close=bars[-1].close,
        vol_base=volume,
        vwap=bars[-1].close if vwap is None else vwap,
        cvd_base=taker_net if _uses_official(bars, taker_net) else flow_net,
        oi_start=None if first is None else first.oi_base,
        oi_end=None if last is None else last.oi_base,
        oi_res=_oi_res(first, last),
        cost_long=_zone(buys, rules) if has_flow else None,
        cost_short=_zone(sells, rules) if has_flow else None,
        cost_any=_zone(traded, rules),
    )
