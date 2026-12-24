"""永续基差计算器（规格 3.2、P5 规格 2.1）：当前值、30 日 z 值、24h 序列、告警。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, get_args

from common.logging import get_logger
from contract import BasisAlert, BasisInfo, BasisPoint, BasisVenue, BasisVenueRow
from market.calc._lookup import HOUR_MS, MINUTE_MS, PCT, nearest
from market.calc.types import BasisInputs
from market.domain import ClosePoint, PriceSnap
from market.rules.model import BasisAlertRule, BasisRules

__all__ = ["basis_info"]

_log = get_logger(__name__)

_VENUES: Final[tuple[BasisVenue, ...]] = get_args(BasisVenue)
_DAY_H: Final = 24
_DAY_MS: Final = _DAY_H * HOUR_MS
_DELTA_HOURS: Final = (1, 4, _DAY_H)
# 契约 `BasisInfo.series_24h` 的长度上限；抽样步长为 1 分钟时首尾都含会多出一点，保留最新的。
_SERIES_MAX_POINTS: Final = 1440
_ALERT_LEVELS: Final[tuple[BasisAlert, ...]] = get_args(BasisAlert)
"""告警档，由低到高（契约里的书写顺序）。"""


@dataclass(frozen=True, slots=True)
class _Stats:
    mean: float | None = None
    std: float | None = None


@dataclass(frozen=True, slots=True)
class _Reading:
    """一种算法得到的当前基差（百分数）与它相对 30 日统计的 z 值。"""

    val_pct: float | None = None
    z: float | None = None


def _point_ts(point: BasisPoint) -> int:
    return point.ts_ms


def _basis_pct(perp: float | None, spot: float | None) -> float | None:
    """`(perp ÷ spot − 1) × 100`；缺任一价格或现货价 ≤ 0 为 None。"""
    if perp is None or spot is None or spot <= 0:
        return None
    return (perp / spot - 1) * PCT


def _venue_rows(inputs: BasisInputs) -> tuple[BasisVenueRow, ...]:
    rows = []
    for venue in _VENUES:
        snap: PriceSnap | None = inputs.prices.get(venue)
        value = None if snap is None else _basis_pct(snap.mark_price, snap.spot_price)
        rows.append(BasisVenueRow(venue=venue, val_pct=value))
    return tuple(rows)


def _history(
    perp: Sequence[ClosePoint], spot: Sequence[ClosePoint], now_ms: int
) -> tuple[BasisPoint, ...]:
    """两条收盘价序列按 `ts_ms` 对齐后的历史基差，严格升序；只保留早于 `now_ms` 的点。"""
    spot_by_ts = {point.ts_ms: point.price for point in spot}
    values: dict[int, float] = {}
    for point in perp:
        if point.ts_ms >= now_ms:
            continue
        value = _basis_pct(point.price, spot_by_ts.get(point.ts_ms))
        if value is not None:
            values[point.ts_ms] = value
    return tuple(BasisPoint(ts_ms=ts, val_pct=values[ts]) for ts in sorted(values))


def _since(history: Sequence[BasisPoint], start_ms: int) -> tuple[BasisPoint, ...]:
    return tuple(point for point in history if point.ts_ms >= start_ms)


def _covered(count: int, window_ms: int, rules: BasisRules) -> bool:
    """窗口内的历史点数占应有点数（窗口 ÷ 抽样步长）的比例是否达到 `min_stats_coverage`。"""
    expected = window_ms / (rules.series_step_min * MINUTE_MS)
    return count / expected >= rules.min_stats_coverage


def _stats(history: Sequence[BasisPoint], now_ms: int, rules: BasisRules) -> _Stats:
    """近 `stats_days` 天的均值与总体标准差；覆盖不足或标准差为 0 时两项都为 None。"""
    window_ms = rules.stats_days * _DAY_MS
    values = [point.val_pct for point in _since(history, now_ms - window_ms)]
    if not values or not _covered(len(values), window_ms, rules):
        if values:
            _log.debug("basis_stats_insufficient", points=len(values),
                       stats_days=rules.stats_days)  # fmt: skip
        return _Stats()
    mean = math.fsum(values) / len(values)
    std = math.sqrt(math.fsum((value - mean) ** 2 for value in values) / len(values))
    if std <= 0:
        return _Stats()
    return _Stats(mean, std)


def _delta(
    current: float | None, history: Sequence[BasisPoint], now_ms: int, hours: int, rules: BasisRules
) -> float | None:
    """当前值 − `hours` 小时前最近的历史点；那一点必须在一个抽样步长之内。"""
    if current is None:
        return None
    step_ms = rules.series_step_min * MINUTE_MS
    past = nearest(history, now_ms - hours * HOUR_MS, step_ms, _point_ts)
    return None if past is None else current - past.val_pct


def _meets(val_pct: float, z: float, rule: BasisAlertRule) -> bool:
    return abs(val_pct) >= rule.abs_val_pct and abs(z) >= rule.abs_z


def _alert_level(val_pct: float | None, z: float | None, rules: BasisRules) -> BasisAlert:
    """|val| 与 |z| 同时达到 super 为 super，达到 regular 为 regular，否则（含缺值）none。"""
    if val_pct is None or z is None:
        return "none"
    if _meets(val_pct, z, rules.super_):
        return "super"
    if _meets(val_pct, z, rules.regular):
        return "regular"
    return "none"


def _reading(val_pct: float | None, stats: _Stats) -> _Reading:
    if val_pct is None or stats.mean is None or stats.std is None:
        return _Reading(val_pct)
    return _Reading(val_pct, (val_pct - stats.mean) / stats.std)


def _direction(reading: _Reading) -> tuple[bool, bool] | None:
    """(溢价还是折价, 高于还是低于 30 日均值)；缺值为 None。"""
    if reading.val_pct is None or reading.z is None:
        return None
    return reading.val_pct > 0, reading.z > 0


def _confirmed_level(mark: _Reading, last: _Reading, rules: BasisRules) -> BasisAlert:
    """标记价与最新价两种基差各自判档，取较低的一档；方向相反为 none。

    标记价与现货最新价来自两个接口，急涨急跌时标记价跟得慢，单看它会报出下一分钟就消失的极端档。
    """
    mark_level = _alert_level(mark.val_pct, mark.z, rules)
    last_level = _alert_level(last.val_pct, last.z, rules)
    level = min(mark_level, last_level, key=_ALERT_LEVELS.index)
    if _direction(mark) != _direction(last):
        level = "none"
    if mark_level != "none":
        _log.debug("basis_alert", alert=level, mark_alert=mark_level, last_alert=last_level,
                   val_pct=mark.val_pct, z30=mark.z,
                   last_val_pct=last.val_pct, last_z30=last.z)  # fmt: skip
    return level


def basis_info(inputs: BasisInputs, now_ms: int, rules: BasisRules) -> BasisInfo:
    """基差 = 永续标记价 ÷ 现货价 − 1（百分数）。

    - `venues`：binance、bybit、okx 各一行（缺价为 null）；顶层 `val_pct` 取 `rules.primary_venue`。
    - 历史基差序列：`perp_closes`（永续**标记价** K 线收盘）与 `spot_closes`（现货 K 线收盘）
      按 `ts_ms` 对齐（只保留两边都有的点）——与当前值是同一种基差，z 值、变化量、折线不混口径。
    - `series_24h`：近 24h 的历史点，最后补上当前值（`ts_ms = now_ms`）；升序。
    - `d1` / `d4` / `d24`：当前值 − 1h / 4h / 24h 前最近的历史点（须在一个抽样步长之内）；
      `min24_pct` / `max24_pct` 取序列极值（近 24h 历史点覆盖不到 `min_stats_coverage` 为 null）。
    - `mean30_pct` / `std30_pct` / `z30`：近 `stats_days` 天历史点的均值、总体标准差与 z 值；
      有效点数占应有点数的比例不到 `min_stats_coverage`、或标准差为 0 时三项为 null。
    - `alert`：标记价基差（即 `val_pct` / `z30`）与「永续最新价 ÷ 现货价 − 1」按同一组均值、标准差
      各判一次档——|val| 与 |z| 同时达到 `super` 为 super，达到 `regular` 为 regular，否则 none——
      取较低的一档；两者方向相反（正负不同，或在均值两侧）、没有永续最新价、`val_pct` 或 `z30`
      为 null 时为 none。最新价只用来核对，不进其他字段。
    """
    venues = _venue_rows(inputs)
    current = next(row.val_pct for row in venues if row.venue == rules.primary_venue)
    history = _history(inputs.perp_closes, inputs.spot_closes, now_ms)
    recent = _since(history, now_ms - _DAY_MS)
    series = recent if current is None else (*recent, BasisPoint(ts_ms=now_ms, val_pct=current))
    values = [point.val_pct for point in series]
    has_range = bool(recent) and _covered(len(recent), _DAY_MS, rules)
    stats = _stats(history, now_ms, rules)
    snap = inputs.prices.get(rules.primary_venue)
    last = None if snap is None else _basis_pct(snap.last_price, snap.spot_price)
    mark = _reading(current, stats)
    d1, d4, d24 = (_delta(current, history, now_ms, hours, rules) for hours in _DELTA_HOURS)
    return BasisInfo(
        val_pct=current,
        z30=mark.z,
        mean30_pct=stats.mean,
        std30_pct=stats.std,
        d1=d1,
        d4=d4,
        d24=d24,
        min24_pct=min(values) if has_range else None,
        max24_pct=max(values) if has_range else None,
        alert=_confirmed_level(mark, _reading(last, stats), rules),
        venues=venues,
        series_24h=series[-_SERIES_MAX_POINTS:],
    )
