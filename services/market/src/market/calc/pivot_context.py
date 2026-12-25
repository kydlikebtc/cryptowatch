"""拐点确认那一刻的盘面（P6 规格 1.2 的 `PivotContext`）。纯函数，不碰时钟、网络、库。

窗口是「极值那根开盘 → 确认那根收盘」。每一项只看自己那类数据：缺哪类只空哪项，七项全缺时没有
盘面。**只用确认时刻及之前的数据**——入参里混进更晚的读数也会被忽略，所以同一个拐点在线上刚确认时、
重启重建时、历史回放时算出来的是同一组数。

缺失条件：
- 量能：确认那根与它之前 30 根同周期 K 线都要在；这 30 根中间缺的周期超过一成就不比了。
- 主动净买入：窗口内有买卖量的分钟占比低于规则下限 `bars.min_coverage`。
- 持仓量：`traps.venues` 每一所在窗口两端都要有读数（不晚于那一刻、早不过
  `traps.oi_tolerance_min`）。少一所就整项为空：换一组场所比，或两端场所不同，得到的都不是持仓的变化。
- 强平额：有强平流的两所，窗口内连接完整的分钟占比都不低于 `bars.min_coverage`；不完整的分钟里
  已知的金额照计。推送本身是抽样的，数值按下限理解。
- 资金费率分位：主场所近 30 天按小时取样（每小时最后一个点），取到的小时数占比不低于
  `bars.min_coverage`，且确认时刻有当时的读数。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from common.logging import get_logger
from contract import PivotContext
from market.calc._lookup import HOUR_MS, MINUTE_MS, PCT, pct_change
from market.calc._traps_oi import build_lookup
from market.domain import FlowHour, FundingSnap, OiSnap, Venue
from market.domain_p2 import TIMEFRAME_MS, BarAgg, LiqBucket
from market.rules.structure_model import StructureRules

__all__ = ["FUNDING_DAYS", "LIQ_VENUES", "ContextInputs", "pivot_context"]

_log = get_logger(__name__)

VOLUME_BARS: Final = 30
"""量能的分母：确认那根之前多少根同周期 K 线。"""
FUNDING_DAYS: Final = 30
"""资金费率分位的回看天数。"""
LIQ_VENUES: Final[tuple[Venue, ...]] = ("binance", "bybit")
"""接了强平流的场所；两所都覆盖到才给强平额，否则不同拐点之间没法比。"""
_FUNDING_HOURS: Final = FUNDING_DAYS * 24
_USD_PER_M: Final = 1_000_000.0
_MULT_DIGITS: Final = 4
_BTC_DIGITS: Final = 3
_PCT_DIGITS: Final = 4
_USD_M_DIGITS: Final = 4
_PCTILE_DIGITS: Final = 2


@dataclass(frozen=True, slots=True)
class ContextInputs:
    """一个拐点的窗口与取到的读数；没有的给空序列。

    Attributes:
        start_ms / end_ms: 窗口 = 极值那根的开盘时刻、确认那根的收盘时刻。
        bars: 本级周期的主序列 K 线，升序，要含确认那根与它之前的 30 根。
        perp / spot: 窗口内主场所永续、现货按小时合计的主动买卖量。
        oi: 场所 → 覆盖窗口两端的持仓量快照，升序。
        liq: 窗口内的强平桶。
        funding: 主场所在确认时刻之前 `FUNDING_DAYS` 天里的费率快照，升序。
    """

    start_ms: int
    end_ms: int
    bars: Sequence[BarAgg]
    perp: Sequence[FlowHour]
    spot: Sequence[FlowHour]
    oi: Mapping[Venue, Sequence[OiSnap]]
    liq: Sequence[LiqBucket]
    funding: Sequence[FundingSnap]

    @property
    def minutes(self) -> float:
        """窗口长度，分钟。"""
        return (self.end_ms - self.start_ms) / MINUTE_MS


def _rounded(value: float, digits: int) -> float:
    """取固定位数，并把 -0.0 归成 0.0：求和顺序带来的末位差不该让两次重建看起来不同。"""
    return round(value, digits) + 0.0


def _volume_multiple(inputs: ContextInputs, min_coverage: float) -> float | None:
    closed = [bar for bar in inputs.bars if bar.close_ms <= inputs.end_ms]
    if len(closed) <= VOLUME_BARS or closed[-1].close_ms != inputs.end_ms:
        return None
    last, base = closed[-1], closed[-1 - VOLUME_BARS : -1]
    periods = (last.open_ms - base[0].open_ms) / TIMEFRAME_MS[last.timeframe]
    mean = math.fsum(bar.vol_base for bar in base) / VOLUME_BARS
    if mean <= 0 or VOLUME_BARS / periods < min_coverage:
        return None
    return _rounded(last.vol_base / mean, _MULT_DIGITS)


def _net_flow(
    hours: Sequence[FlowHour], inputs: ContextInputs, min_coverage: float
) -> float | None:
    seen = [hour for hour in hours if hour.open_ms < inputs.end_ms]
    if not seen or sum(hour.minutes for hour in seen) / inputs.minutes < min_coverage:
        return None
    return _rounded(math.fsum(hour.buy_base - hour.sell_base for hour in seen), _BTC_DIGITS)


def _oi_change(inputs: ContextInputs, rules: StructureRules) -> float | None:
    before, after = 0.0, 0.0
    for venue in rules.traps.venues:
        lookup = build_lookup(inputs.oi.get(venue, ()), venue, rules.traps.oi_tolerance_min)
        first, last = lookup.at(inputs.start_ms), lookup.at(inputs.end_ms)
        if first is None or last is None:
            return None
        before, after = before + first, after + last
    change = pct_change(after, before)
    return None if change is None else _rounded(change, _PCT_DIGITS)


def _liquidated(inputs: ContextInputs, min_coverage: float) -> tuple[float, float] | None:
    """（多头, 空头）强平额，百万美元；任一所覆盖不够为 None。"""
    longs: list[float] = []
    shorts: list[float] = []
    for venue in LIQ_VENUES:
        own = [
            b for b in inputs.liq
            if b.venue == venue and inputs.start_ms <= b.open_ms < inputs.end_ms
        ]  # fmt: skip
        if sum(bucket.complete for bucket in own) / inputs.minutes < min_coverage:
            return None
        longs.extend(bucket.long_usd for bucket in own)
        shorts.extend(bucket.short_usd for bucket in own)
    return (
        _rounded(math.fsum(longs) / _USD_PER_M, _USD_M_DIGITS),
        _rounded(math.fsum(shorts) / _USD_PER_M, _USD_M_DIGITS),
    )


def _funding_percentile(inputs: ContextInputs, rules: StructureRules) -> float | None:
    """确认时刻的费率在近 30 天逐小时取样里的位置：（更低的个数 + 相同的一半）÷ 总数。"""
    hourly: dict[int, float] = {}
    first_hour = inputs.end_ms // HOUR_MS - _FUNDING_HOURS
    latest: FundingSnap | None = None
    for snap in inputs.funding:
        hour = (snap.ts_ms - 1) // HOUR_MS  # 整点那一刻的读数归它刚结束的那个小时
        if hour >= first_hour and snap.ts_ms <= inputs.end_ms:
            hourly[hour], latest = snap.rate_8h_pct, snap
    if latest is None or len(hourly) / _FUNDING_HOURS < rules.bars.min_coverage:
        return None
    if inputs.end_ms - latest.ts_ms > rules.traps.oi_tolerance_min * MINUTE_MS:
        return None
    current = latest.rate_8h_pct
    below = sum(rate < current for rate in hourly.values())
    equal = sum(rate == current for rate in hourly.values())
    return _rounded((below + equal / 2) / len(hourly) * PCT, _PCTILE_DIGITS)


def pivot_context(inputs: ContextInputs, rules: StructureRules) -> PivotContext | None:
    """一个已确认拐点当时的盘面；七项都算不出时为 None。

    Raises:
        ValueError: 窗口右端不晚于左端，或持仓量快照的场所、顺序不对（调用方的编程错误）。
    """
    if inputs.end_ms <= inputs.start_ms:
        raise ValueError(f"窗口右端必须晚于左端: {inputs.start_ms} → {inputs.end_ms}")
    coverage = rules.bars.min_coverage
    liquidated = _liquidated(inputs, coverage)
    values = {
        "vol_x": _volume_multiple(inputs, coverage),
        "perp_net_btc": _net_flow(inputs.perp, inputs, coverage),
        "spot_net_btc": _net_flow(inputs.spot, inputs, coverage),
        "oi_chg_pct": _oi_change(inputs, rules),
        "liq_long_usd_m": None if liquidated is None else liquidated[0],
        "liq_short_usd_m": None if liquidated is None else liquidated[1],
        "funding_pctile": _funding_percentile(inputs, rules),
    }
    missing = [name for name, value in values.items() if value is None]
    if missing:
        _log.debug(
            "pivot_context_incomplete",
            start_ms=inputs.start_ms,
            end_ms=inputs.end_ms,
            missing=missing,
        )
    return None if len(missing) == len(values) else PivotContext.model_validate(values)
