"""大户倾向（规格 6.4）：公开多空统计的比例、变化、分位、z 值与跨所共识。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from chain.calc.mathx import percentile_rank, zscore
from chain.domain import DataRes, RatioPoint
from chain.rules import CexRules
from common.logging import get_logger
from contract import (
    TILT_DERIVED_VENUES,
    TILT_ROWS,
    CexTilt,
    CexVenue,
    RatioKind,
    TiltConsensus,
    TiltDerived,
    TiltLabel,
    TiltRow,
)

__all__ = ["build_tilt", "live_tilt"]

_log = get_logger(__name__)
_HOUR_MS: Final = 3_600_000
_DAY_MS: Final = 24 * _HOUR_MS
_PERIOD_MS: Final[Mapping[DataRes, int]] = {"5m": 300_000, "1h": _HOUR_MS}
_PCT: Final = 100.0
_SHARE_DP: Final = 2
_DELTA_DP: Final = 3
_RATIO_DP: Final = 4


@dataclass(frozen=True, slots=True)
class _Stats:
    """一行的计算结果；`share` 是未取整的当前多头占比，`is_live` 为 False 表示它已经停更。"""

    share: float | None = None
    d1h: float | None = None
    d24h: float | None = None
    pctl: float | None = None
    z: float | None = None
    as_of_ms: int | None = None
    is_live: bool = True

    @property
    def live_share(self) -> float | None:
        """没有停更的当前占比；停更为 None。"""
        return self.share if self.is_live else None


def build_tilt(
    ratios: Mapping[tuple[CexVenue, RatioKind], Sequence[RatioPoint]],
    *,
    venues: Sequence[CexVenue],
    now_ms: int,
    rules: CexRules,
) -> CexTilt:
    """固定 7 行 + 2 行派生 + 共识。

    - 当前值取不晚于 `now_ms` 的最近一点；`d1h` / `d24h` 取 1 / 24 小时前容差一个周期内的点，
      没有为 null，单位百分点。
    - 分位与 z 只用各自基线粒度与窗口内的点；样本数不足应有数量的 `min_sample_ratio` 时为 null。
    - 派生：户均仓位比 = `(p ÷ (1 − p)) ÷ (a_top ÷ (1 − a_top))`，分歧 = `(a_top − a_all) × 100`，
      净多指数 = `2p − 1`；缺项或分母为 0 时为 null。
    - 共识比较币安与 OKX 各自 `top_position` 的 z 值；缺任一所为 null。
    - 不在 `venues` 里的场所保留行，数值全为 null。
    """
    return live_tilt(ratios, venues=venues, now_ms=now_ms, rules=rules, max_periods=None)


def live_tilt(
    ratios: Mapping[tuple[CexVenue, RatioKind], Sequence[RatioPoint]],
    *,
    venues: Sequence[CexVenue],
    now_ms: int,
    rules: CexRules,
    max_periods: int | None,
) -> CexTilt:
    """同 `build_tilt`，另加新鲜度：最近一点超过自身粒度的 `max_periods` 个周期就算停更。

    停更的行占比照给（带 `as_of_ms`），分位、z 与用到它的派生指标为 null，共识随之为 null：它们说的
    是「现在偏不偏」，旧点说明不了。
    """
    stats = {
        key: _stats(key, ratios.get(key, ()), now_ms, rules, max_periods)
        if key[0] in venues
        else _Stats()
        for key in TILT_ROWS
    }
    return CexTilt(
        rows=tuple(_row(key, stats[key]) for key in TILT_ROWS),
        derived=tuple(_derived(venue, stats) for venue in TILT_DERIVED_VENUES),
        consensus=_consensus(stats, rules),
        notes=rules.tilt.notes,
    )


def _stats(
    key: tuple[CexVenue, RatioKind],
    points: Sequence[RatioPoint],
    now_ms: int,
    rules: CexRules,
    max_periods: int | None,
) -> _Stats:
    known = [point for point in points if point.ts_ms <= now_ms]
    if not known:
        return _Stats()
    base = rules.tilt.baseline[key[0]]
    # 同一时刻两种粒度都有时取基线粒度的那个。
    current = max(known, key=lambda p: (p.ts_ms, p.period == base.period))
    since_ms = now_ms - base.window_days * _DAY_MS
    window = [p.long_share for p in known if p.period == base.period and p.ts_ms > since_ms]
    enough = len(window) >= base.expected_samples * rules.tilt.min_sample_ratio
    if not enough:
        _log.debug("cex_tilt_baseline_short", venue=key[0], kind=key[1], samples=len(window),
                   expected=base.expected_samples)  # fmt: skip
    age_ms = now_ms - current.ts_ms
    is_live = max_periods is None or age_ms <= max_periods * _PERIOD_MS[current.period]
    if not is_live:
        _log.info("cex_tilt_stale", venue=key[0], kind=key[1], as_of_ms=current.ts_ms,
                  age_ms=age_ms)  # fmt: skip
    pctl = percentile_rank(window, current.long_share) if enough and is_live else None
    z = zscore(window, current.long_share) if enough and is_live else None
    return _Stats(
        share=current.long_share,
        d1h=_change(known, current, _HOUR_MS),
        d24h=_change(known, current, _DAY_MS),
        pctl=None if pctl is None else round(pctl, _SHARE_DP),
        z=None if z is None else round(z, _RATIO_DP),
        as_of_ms=current.ts_ms,
        is_live=is_live,
    )


def _change(known: Sequence[RatioPoint], current: RatioPoint, ago_ms: int) -> float | None:
    """较 `ago_ms` 之前的变化（百分点）：取容差一个周期内最近的点，同样近时先同粒度、再较早。"""
    target_ms = current.ts_ms - ago_ms
    tolerance_ms = _PERIOD_MS[current.period]
    near = [
        point
        for point in known
        if abs(point.ts_ms - target_ms) <= tolerance_ms and point.ts_ms < current.ts_ms
    ]
    if not near:
        return None
    past = min(near, key=lambda p: (abs(p.ts_ms - target_ms), p.period != current.period, p.ts_ms))
    return round((current.long_share - past.long_share) * _PCT, _DELTA_DP)


def _row(key: tuple[CexVenue, RatioKind], stats: _Stats) -> TiltRow:
    venue, kind = key
    return TiltRow(
        venue=venue,
        kind=kind,
        long_share_pct=None if stats.share is None else round(stats.share * _PCT, _SHARE_DP),
        d1h=stats.d1h,
        d24h=stats.d24h,
        pctl=stats.pctl,
        z=stats.z,
        as_of_ms=stats.as_of_ms,
    )


def _odds(share: float | None) -> float | None:
    """多 ÷ 空；占比为 0 或 1 时没有意义，为 None。"""
    return None if share is None or not 0 < share < 1 else share / (1 - share)


def _derived(venue: CexVenue, stats: Mapping[tuple[CexVenue, RatioKind], _Stats]) -> TiltDerived:
    position = stats[(venue, "top_position")].live_share
    account = stats[(venue, "top_account")].live_share
    everyone = stats[(venue, "all_account")].live_share
    position_odds, account_odds = _odds(position), _odds(account)
    return TiltDerived(
        venue=venue,
        size_ratio=None
        if position_odds is None or account_odds is None
        else round(position_odds / account_odds, _RATIO_DP),
        divergence_pp=None
        if account is None or everyone is None
        else round((account - everyone) * _PCT, _DELTA_DP),
        net_long_index=None if position is None else round(2 * position - 1, _RATIO_DP),
    )


def _consensus(
    stats: Mapping[tuple[CexVenue, RatioKind], _Stats], rules: CexRules
) -> TiltConsensus:
    z_binance = stats[("binance", "top_position")].z
    z_okx = stats[("okx", "top_position")].z
    label: TiltLabel | None = None
    if z_binance is not None and z_okx is not None:
        label = _consensus_label(z_binance, z_okx, rules.tilt.z_min)
        _log.debug("cex_tilt_consensus", label=label, z_binance=z_binance, z_okx=z_okx,
                   z_min=rules.tilt.z_min)  # fmt: skip
    return TiltConsensus(label=label, z_binance=z_binance, z_okx=z_okx, z_min=rules.tilt.z_min)


def _consensus_label(z_binance: float, z_okx: float, z_min: float) -> TiltLabel:
    if min(abs(z_binance), abs(z_okx)) < z_min:
        return "neutral"
    if (z_binance > 0) != (z_okx > 0):
        return "split"
    return "aligned_long" if z_binance > 0 else "aligned_short"
