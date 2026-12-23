"""资金费率计算器（规格 3.2）：折 8h、变化量、费率状态。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, cast

from common.logging import get_logger
from contract import FUNDING_VENUES, FundingRow, FundingVenue
from market.calc._lookup import HOUR_MS, MINUTE_MS, nearest, pct_change
from market.calc.types import FundingInputs
from market.domain import FundingSnap, OiSnap, PriceSnap
from market.rules.funding_states import FundingState, resolve_state
from market.rules.model import FundingRules

__all__ = ["funding_rows"]

_log = get_logger(__name__)

_VENUES: Final = cast("tuple[FundingVenue, ...]", FUNDING_VENUES)
_STATE_LOOKBACK_H: Final = 4


@dataclass(frozen=True, slots=True)
class _Point:
    """一个带时刻的数值（费率、OI 或价格统一成这个形状再取点）。"""

    ts_ms: int
    value: float


def _point_ts(point: _Point) -> int:
    return point.ts_ms


def _rate_points(snaps: Sequence[FundingSnap]) -> list[_Point]:
    return [_Point(s.ts_ms, s.rate_8h_pct) for s in snaps]


def _oi_points(snaps: Sequence[OiSnap]) -> list[_Point]:
    return [_Point(s.ts_ms, s.oi_base) for s in snaps]


def _price_points(snaps: Sequence[PriceSnap]) -> list[_Point]:
    """价格取 last_price，没有则 mark_price；两者都没有的快照丢弃。"""
    points = []
    for snap in snaps:
        price = snap.last_price if snap.last_price is not None else snap.mark_price
        if price is not None:
            points.append(_Point(snap.ts_ms, price))
    return points


def _at(points: Sequence[_Point], target_ms: int, tolerance_ms: float) -> float | None:
    found = nearest(points, target_ms, tolerance_ms, _point_ts)
    return None if found is None else found.value


def _delta(points: Sequence[_Point], now_ms: int, hours: int, tolerance_ms: float) -> float | None:
    """当前值 − `hours` 小时前的值；任一端取不到为 None。"""
    current = _at(points, now_ms, tolerance_ms)
    past = _at(points, now_ms - hours * HOUR_MS, tolerance_ms)
    if current is None or past is None:
        return None
    return current - past


def _change_pct(
    points: Sequence[_Point], now_ms: int, hours: int, tolerance_ms: float
) -> float | None:
    """相对 `hours` 小时前的变化百分比；任一端取不到、或旧值 ≤ 0 为 None。"""
    current = _at(points, now_ms, tolerance_ms)
    past = _at(points, now_ms - hours * HOUR_MS, tolerance_ms)
    if current is None or past is None:
        return None
    return pct_change(current, past)


def _current_snap(
    snaps: Sequence[FundingSnap], now_ms: int, tolerance_ms: float
) -> FundingSnap | None:
    """最新快照；距 `now_ms` 超过容差视为没有当前值（不拿过期数据冒充）。"""
    if not snaps:
        return None
    latest = snaps[-1]
    return latest if abs(now_ms - latest.ts_ms) <= tolerance_ms else None


def _row(
    venue: FundingVenue, inputs: FundingInputs | None, now_ms: int, rules: FundingRules
) -> FundingRow:
    tolerance_ms = rules.lookback_tolerance_min * MINUTE_MS
    funding = inputs.funding if inputs is not None else ()
    current = _current_snap(funding, now_ms, tolerance_ms)
    rates = _rate_points(funding) if current is not None else []
    oi_d4 = _change_pct(
        _oi_points(inputs.oi if inputs else ()), now_ms, _STATE_LOOKBACK_H, tolerance_ms
    )
    px_d4 = _change_pct(
        _price_points(inputs.prices if inputs else ()), now_ms, _STATE_LOOKBACK_H, tolerance_ms
    )
    rate = current.rate_8h_pct if current is not None else None
    state: FundingState | None = None
    if rate is not None and oi_d4 is not None and px_d4 is not None:
        state = resolve_state(rules, rate, oi_d4, px_d4)
    elif funding:
        _log.debug("funding_state_incomplete", venue=venue, has_rate=rate is not None,
                   has_oi_d4=oi_d4 is not None, has_px_d4=px_d4 is not None)  # fmt: skip
    return FundingRow(
        venue=venue,
        rate_8h_pct=rate,
        interval_h=current.interval_h if current is not None else None,
        d1=_delta(rates, now_ms, 1, tolerance_ms),
        d4=_delta(rates, now_ms, 4, tolerance_ms),
        d24=_delta(rates, now_ms, 24, tolerance_ms),
        oi_d4_pct=oi_d4,
        px_d4_pct=px_d4,
        state_code=state.code if state else None,
        state_label=state.label if state else None,
        tone=state.tone if state else None,
    )


def funding_rows(
    inputs: Sequence[FundingInputs], now_ms: int, rules: FundingRules
) -> tuple[FundingRow, ...]:
    """每个场所一行，顺序固定为 `contract.FUNDING_VENUES`（缺输入的场所补全 null 行）。

    - `rate_8h_pct` = 最新快照的 `FundingSnap.rate_8h_pct`；`interval_h` 同取最新快照。
      最新快照距 `now_ms` 超过 `rules.lookback_tolerance_min` 时视为没有当前值（整行费率为 null）。
    - `d1` / `d4` / `d24` = 当前 `rate_8h_pct` − N 小时前的值；N 小时前取时间最接近
      `now_ms − N×3600_000` 的快照，偏差超过 `rules.lookback_tolerance_min` 则为 null。
    - `oi_d4_pct` / `px_d4_pct` = 相对 4h 前的变化百分比（同样的取点与容差）。
    - 状态：水位取 `rules.levels` 里第一个满足 `rate_8h_pct ≥ min_rate_8h_pct` 的（末档兜底）；
      方向按 `oi_flat_pct` / `px_flat_pct` 的死区分 up / down / flat，查 `rules.motions`；
      `state_code = f"{level.code}_{motion.code}"`，
      `state_label = f"{level.label}·{motion.label}"`，`tone = level.tone or motion.tone`。
      三项输入任一缺失则 `state_*` 与 `tone` 全为 null。

    Raises:
        ValueError: 同一场所给了两份输入，或规则不完备（缺兜底水位 / 方向组合）。
    """
    by_venue: dict[str, FundingInputs] = {}
    for item in inputs:
        if item.venue in by_venue:
            raise ValueError(f"费率输入里场所重复: {item.venue}")
        by_venue[item.venue] = item
    rows = tuple(_row(venue, by_venue.get(venue), now_ms, rules) for venue in _VENUES)
    _log.debug(
        "funding_rows_built",
        venues_with_rate=[r.venue for r in rows if r.rate_8h_pct is not None],
        states=[r.state_code for r in rows],
    )
    return rows
