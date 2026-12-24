"""全所 OI 计算器（规格 3.2、P5 规格 1.3 / 2.2）：币数量 / 美元、变化量、逐小时归因。

输入的 `OiSnap` 一律是单边口径（见其文档），各所才能直接相加；这里不做任何口径换算。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal, cast

from common.logging import get_logger
from contract import OI_VENUES, OiFlow, OiRow, OiVenue
from market.calc._lookup import HOUR_MS, MINUTE_MS, PCT, nearest
from market.calc.types import OiInputs
from market.domain import Bar1m, OiSnap
from market.domain_p6 import TakerHour
from market.rules.model import OiRules

__all__ = ["oi_rows"]

_log = get_logger(__name__)

FlowKind = Literal["open_long", "close_long", "open_short", "close_short", "unknown"]

_VENUES: Final = cast("tuple[OiVenue, ...]", OI_VENUES)
_TOTAL: Final = "total"
_PARTS: Final = tuple(venue for venue in _VENUES if venue != _TOTAL)
"""参与合计的场所（除 total 外的全部契约场所）。"""
_FLOW_KINDS: Final[tuple[FlowKind, ...]] = (
    "open_long", "close_long", "open_short", "close_short", "unknown",
)  # fmt: skip
_MIXED: Final = "mixed"
_FLOW_HOURS: Final = 24
_MINUTES_PER_HOUR: Final = HOUR_MS // MINUTE_MS
_USD_PER_M: Final = 1_000_000.0
_INVERSE_VENUES: Final = frozenset({"binance_coinm"})
"""反向合约场所：一张是固定美元面值，同样的张数折成的币数量随价格反着变。"""
# (价格方向, OI 方向) → 归因；方向取 +1 / −1。
_QUADRANTS: Final[Mapping[tuple[int, int], FlowKind]] = {
    (1, 1): "open_long",
    (-1, -1): "close_long",
    (-1, 1): "open_short",
    (1, -1): "close_short",
}


@dataclass(frozen=True, slots=True)
class _VenueStats:
    """一个场所算出的中间结果；`past_24h` 留给 total 行算 `d24_pct` 的分母。"""

    oi_base: float | None = None
    oi_usd: float | None = None
    d4: float | None = None
    d24: float | None = None
    past_24h: float | None = None
    flow: Mapping[FlowKind, float] | None = None


def _snap_ts(snap: OiSnap) -> int:
    return snap.ts_ms


def _sign(value: float) -> int:
    return (value > 0) - (value < 0)


@dataclass(frozen=True, slots=True)
class _Cvd:
    """一个小时的主动净量，以及它是不是交易所公布的小时值（否则为逐分钟累加）。"""

    net: float
    official: bool


def _hour_cvd(bars: Sequence[Bar1m], official: TakerHour | None, rules: OiRules) -> _Cvd | None:
    """逐分钟的够 `rules.min_hour_minutes` 根就用它，不够才用官方小时值；两者不混加。"""
    nets = [net for bar in bars if (net := bar.net_base) is not None]
    if len(nets) >= rules.min_hour_minutes:
        return _Cvd(sum(nets), official=False)
    return None if official is None else _Cvd(official.net_base, official=True)


def _oi_delta(venue: OiVenue, first: OiSnap, last: OiSnap) -> float:
    """两张快照之间的 ΔOI，币数量。

    反向合约按张数（即美元面值）的变化算，再用末端价折成币：直接减币数量的话，张数没动、
    只是涨价也会得到负数，归因就成了价格方向的复述。末端已无持仓、没有价可用时退回起点的价。
    """
    if venue not in _INVERSE_VENUES:
        return last.oi_base - first.oi_base
    quote = last if last.oi_usd > 0 else first
    if quote.oi_usd <= 0:
        return 0.0
    return (last.oi_usd - first.oi_usd) * quote.oi_base / quote.oi_usd


def _hour_flow(
    start_ms: int,
    inputs: OiInputs,
    bars: Sequence[Bar1m],
    cvd: _Cvd | None,
    rules: OiRules,
    tolerance_ms: int,
) -> tuple[FlowKind, float] | None:
    """一个整点小时的归因 `(类别, |ΔOI|)`；缺 OI、缺 1m 条或买卖量太少时为 None（该小时跳过）。

    `bars` 是开盘时刻落在这个小时内的 1m 条：必须 60 根齐全（价格方向要用首尾两根），其中有
    买卖量的至少 `rules.min_hour_minutes` 根——不完整的成交桶不会被并入 `Bar1m`，断线几秒就会
    少一分钟。CVD 方向按现有分钟的净量之和定，不为缺的分钟放大；分钟太少而有官方小时值时用它。
    """
    first = nearest(inputs.snaps, start_ms, tolerance_ms, _snap_ts)
    last = nearest(inputs.snaps, start_ms + HOUR_MS, tolerance_ms, _snap_ts)
    if first is None or last is None or cvd is None or len(bars) != _MINUTES_PER_HOUR:
        return None
    delta = _oi_delta(inputs.venue, first, last)
    if abs(delta) < rules.flat_oi_base:
        return "unknown", 0.0
    price_dir = _sign(bars[-1].close - bars[0].open)
    cvd_dir = _sign(cvd.net)
    if price_dir == 0 or cvd_dir == -price_dir:
        return "unknown", abs(delta)
    oi_dir = 1 if delta >= 0 else -1
    return _QUADRANTS[(price_dir, oi_dir)], abs(delta)


def _bars_by_hour(bars: Sequence[Bar1m], first_ms: int, end_ms: int) -> dict[int, list[Bar1m]]:
    """把 `[first_ms, end_ms)` 内的 1m 条按整点小时分组（同一分钟重复的条只留第一根）。"""
    grouped: dict[int, list[Bar1m]] = {}
    seen: set[int] = set()
    for bar in bars:
        if not first_ms <= bar.open_ms < end_ms or bar.open_ms in seen:
            continue
        seen.add(bar.open_ms)
        grouped.setdefault(bar.open_ms - (bar.open_ms - first_ms) % HOUR_MS, []).append(bar)
    return grouped


def _flow_24h(
    inputs: OiInputs, now_ms: int, rules: OiRules, tolerance_ms: int
) -> Mapping[FlowKind, float] | None:
    """近 24 个整点小时的归因合计；可归因小时数不足 `rules.min_hours` 为 None。"""
    end_ms = now_ms - now_ms % HOUR_MS
    first_ms = end_ms - _FLOW_HOURS * HOUR_MS
    grouped = _bars_by_hour(inputs.bars, first_ms, end_ms)
    published = {hour.open_ms: hour for hour in inputs.taker_hours}
    totals: dict[FlowKind, float] = dict.fromkeys(_FLOW_KINDS, 0.0)
    hours = official_hours = 0
    for index in range(_FLOW_HOURS):
        start_ms = first_ms + index * HOUR_MS
        in_hour = grouped.get(start_ms, [])
        cvd = _hour_cvd(in_hour, published.get(start_ms), rules)
        result = _hour_flow(start_ms, inputs, in_hour, cvd, rules, tolerance_ms)
        if result is None:
            continue
        hours += 1
        official_hours += cvd is not None and cvd.official
        totals = {**totals, result[0]: totals[result[0]] + result[1]}
    if official_hours:
        _log.info("oi_flow_uses_official_hours", venue=inputs.venue, official_hours=official_hours,
                  minute_hours=hours - official_hours)  # fmt: skip
    if hours < rules.min_hours:
        if grouped:
            _log.debug("oi_flow_insufficient", venue=inputs.venue, hours=hours,
                       min_hours=rules.min_hours)  # fmt: skip
        return None
    return totals


def _venue_stats(inputs: OiInputs, now_ms: int, rules: OiRules, tolerance_ms: int) -> _VenueStats:
    """一个场所的现值、变化量与归因；最新快照距 `now_ms` 超过容差视为没有现值。"""
    flow = _flow_24h(inputs, now_ms, rules, tolerance_ms)
    current = nearest(inputs.snaps[-1:], now_ms, tolerance_ms, _snap_ts)
    if current is None:
        if inputs.snaps:
            _log.debug("oi_current_stale", venue=inputs.venue, latest_ms=inputs.snaps[-1].ts_ms,
                       now_ms=now_ms)  # fmt: skip
        return _VenueStats(flow=flow)
    past_4h = nearest(inputs.snaps, now_ms - 4 * HOUR_MS, tolerance_ms, _snap_ts)
    past_24h = nearest(inputs.snaps, now_ms - 24 * HOUR_MS, tolerance_ms, _snap_ts)
    return _VenueStats(
        oi_base=current.oi_base,
        oi_usd=current.oi_usd,
        d4=None if past_4h is None else current.oi_base - past_4h.oi_base,
        d24=None if past_24h is None else current.oi_base - past_24h.oi_base,
        past_24h=None if past_24h is None else past_24h.oi_base,
        flow=flow,
    )


def _sum_complete(values: Sequence[float | None]) -> float | None:
    """全部有值才求和；缺任何一项（或一项都没有）就是 None。"""
    present = [v for v in values if v is not None]
    return sum(present) if present and len(present) == len(values) else None


def _total_stats(stats: Sequence[_VenueStats]) -> _VenueStats:
    """合计行。`stats` 是全部应有场所各一份（缺输入的场所给空的 `_VenueStats`）。

    现值是**当前有值**的场所之和（缺的那几所由调用方点名）。Δ4h / Δ24h 要求计入现值的每个场所
    在过去那一端也有值，否则为 None：这样合计与它的变化量永远是同一组场所，不会出现「某所掉线 →
    合计腰斩而 Δ24h 不变」，也不会把「历史刚开始积累的那一所」整个算成增量。`flow` 为有归因的
    场所之和（只有带成交流的场所才有归因，本来就不是全所口径）。
    """
    counted = [s for s in stats if s.oi_base is not None]
    flows = [s.flow for s in stats if s.flow is not None]
    flow: Mapping[FlowKind, float] | None = None
    if flows:
        flow = {kind: sum(f[kind] for f in flows) for kind in _FLOW_KINDS}
    return _VenueStats(
        oi_base=_sum_complete([s.oi_base for s in counted]),
        oi_usd=_sum_complete([s.oi_usd for s in counted]),
        d4=_sum_complete([s.d4 for s in counted]),
        d24=_sum_complete([s.d24 for s in counted]),
        past_24h=_sum_complete([s.past_24h for s in counted]),
        flow=flow,
    )


def _missing_venues(stats: Sequence[_VenueStats]) -> tuple[OiVenue, ...]:
    """合计行没算进去的场所，顺序同 `_PARTS`；五家全缺时为空（此时合计本身就是 null）。"""
    missing = tuple(v for v, s in zip(_PARTS, stats, strict=True) if s.oi_base is None)
    return () if len(missing) == len(_PARTS) else missing


def _verdict(flow: Mapping[FlowKind, float], rules: OiRules) -> str:
    """占比最大的一类达到 `dominant_share` 用它的标签，否则（含全为 0）用 mixed。"""
    total = sum(flow.values())
    top = max(_FLOW_KINDS, key=lambda kind: flow[kind])
    if total > 0 and flow[top] / total >= rules.dominant_share:
        return rules.verdict_labels[top]
    return rules.verdict_labels[_MIXED]


def _to_flow(flow: Mapping[FlowKind, float]) -> OiFlow:
    return OiFlow(
        open_long=flow["open_long"],
        close_long=flow["close_long"],
        open_short=flow["open_short"],
        close_short=flow["close_short"],
        unknown=flow["unknown"],
    )


def _to_row(
    venue: OiVenue, stats: _VenueStats, rules: OiRules, missing: tuple[OiVenue, ...] = ()
) -> OiRow:
    d24_pct = None
    if stats.d24 is not None and stats.past_24h is not None and stats.past_24h > 0:
        d24_pct = stats.d24 / stats.past_24h * PCT
    return OiRow(
        venue=venue,
        oi_btc=stats.oi_base,
        oi_usd_m=None if stats.oi_usd is None else stats.oi_usd / _USD_PER_M,
        d4_btc=stats.d4,
        d24_btc=stats.d24,
        d24_pct=d24_pct,
        flow_24h=None if stats.flow is None else _to_flow(stats.flow),
        verdict=None if stats.flow is None else _verdict(stats.flow, rules),
        missing_venues=missing,
    )


def oi_rows(
    inputs: Sequence[OiInputs], now_ms: int, rules: OiRules, *, tolerance_ms: int
) -> tuple[OiRow, ...]:
    """6 行，顺序固定为 `contract.OI_VENUES`（第一行 total；缺输入的场所补全 null 行）。

    - `oi_btc` / `oi_usd_m` 取最新快照（距 `now_ms` 超过 `tolerance_ms` 视为没有现值）；
      `d4_btc` / `d24_btc` 相对 4h / 24h 前（取点容差
      `tolerance_ms`，超出为 null）；`d24_pct = d24_btc ÷ 24h 前的 oi_btc × 100`。
    - `flow_24h`：把近 24h 切成 24 个整点小时，每小时取 ΔOI（小时末 − 小时初）、价格方向
      （该小时最后一根 1m 收盘价 − 第一根 1m **开盘价**）与 CVD 方向（该小时 `net_base` 之和）：
      价↑OI↑=开多，价↓OI↓=平多，价↓OI↑=开空，价↑OI↓=平空；CVD 方向与价格方向相反记 unknown；
      各类累加 |ΔOI|。有买卖量的分钟少于 `rules.min_hour_minutes` 时改用交易所公布的小时值
      （`OiInputs.taker_hours`），也没有就跳过；缺 OI、缺价的小时同样跳过；
      可归因小时数 < `rules.min_hours` 时 `flow_24h` 与 `verdict` 为 null。
      币本位的 ΔOI 按张数算、用小时末价折成币（见 `_oi_delta`），所以各类之和与 `d24_btc`
      对不上是正常的：后者是币数量之差，含价格变动的影响。
    - `verdict`：占比最大的一类达到 `rules.dominant_share` 用它的标签，否则用 "mixed"。
    - total 行：`oi_btc` / `oi_usd_m` 是当前有值的场所之和，没算进去的写在 `missing_venues`；
      五家全缺时为 null 且不点名。`d4_btc` / `d24_btc` / `d24_pct` 只在计入合计的每个场所过去
      那一端也有值时给出（合计与其变化量始终是同一组场所）；`flow_24h` 为有归因的场所之和。

    Raises:
        ValueError: `tolerance_ms` 为负、输入里出现 "total" 或同一场所给了两份。
    """
    if tolerance_ms < 0:
        raise ValueError(f"tolerance_ms 不能为负: {tolerance_ms}")
    by_venue: dict[str, _VenueStats] = {}
    for item in inputs:
        if item.venue == _TOTAL:
            raise ValueError("OI 输入不能包含 total：合计行由计算器生成")
        if item.venue in by_venue:
            raise ValueError(f"OI 输入里场所重复: {item.venue}")
        by_venue[item.venue] = _venue_stats(item, now_ms, rules, tolerance_ms)
    per_venue = [by_venue.get(venue, _VenueStats()) for venue in _PARTS]
    missing = _missing_venues(per_venue)
    total = _to_row(_TOTAL, _total_stats(per_venue), rules, missing)
    if missing:
        _log.warning("oi_total_partial", missing_venues=list(missing), oi_btc=total.oi_btc)
    rows = (
        total,
        *(_to_row(venue, s, rules) for venue, s in zip(_PARTS, per_venue, strict=True)),
    )
    _log.debug("oi_rows_built", venues_with_oi=[r.venue for r in rows if r.oi_btc is not None],
               venues_with_flow=[r.venue for r in rows if r.flow_24h is not None])  # fmt: skip
    return rows
