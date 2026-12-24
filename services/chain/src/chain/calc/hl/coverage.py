"""覆盖率、新鲜度与每分钟汇总（规格 5.3 / 5.5）。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Final

from chain.calc.hl._units import notional, pct_of, total_size, usd_m
from chain.domain import HlAggSample, HlCtx, TrackedPosition
from chain.rules import FreshnessRules, HlCalcRules
from common.logging import get_logger
from contract import CoverageState, HlCoverage

__all__ = ["build_agg_sample", "build_coverage", "split_fresh", "stale_share_pct"]

_log = get_logger(__name__)

_SECOND_MS: Final = 1_000
_MINUTE_MS: Final = 60_000
_FULL_PCT: Final = 100.0


def split_fresh(
    positions: Sequence[TrackedPosition], now_ms: int, freshness: FreshnessRules
) -> tuple[tuple[TrackedPosition, ...], tuple[TrackedPosition, ...]]:
    """按所在层的时限把仓位分成 `(新鲜, 过期)`，各自保持输入顺序。

    `now_ms − last_ok_ms` 不超过时限为新鲜（恰好等于算新鲜）；`cold` 层没有时限，一律算过期。
    """

    def is_fresh(row: TrackedPosition) -> bool:
        limit_s = freshness.limit_s(row.tier)
        return limit_s is not None and now_ms - row.last_ok_ms <= limit_s * _SECOND_MS

    return (
        tuple(row for row in positions if is_fresh(row)),
        tuple(row for row in positions if not is_fresh(row)),
    )


def stale_share_pct(
    fresh: Sequence[TrackedPosition], stale: Sequence[TrackedPosition]
) -> float | None:
    """过期仓位占全部仓位数量的百分之几；一个仓位都没有为 None。"""
    stale_size = total_size(r.position for r in stale)
    whole = total_size(r.position for r in fresh) + stale_size
    return stale_size / whole * _FULL_PCT if whole > 0 else None


def _coverage_pct(fresh: Sequence[TrackedPosition], ctx: HlCtx | None) -> float | None:
    """保留 2 位小数。状态与磁力都按这个对外的值判定，显示与状态不会互相矛盾。"""
    if ctx is None:
        return None
    return pct_of(total_size(r.position for r in fresh), ctx.oi_base)


def _liq_px_missing_pct(
    fresh: Sequence[TrackedPosition], price: float, min_pos_usd: float
) -> float | None:
    big = [r.position for r in fresh if notional(r.position, price) >= min_pos_usd]
    return pct_of(total_size(p for p in big if p.liq_price is None), total_size(big))


def _state(
    pct: float | None,
    fresh: Sequence[TrackedPosition],
    stale: Sequence[TrackedPosition],
    was_ok: bool,
    rules: HlCalcRules,
) -> CoverageState:
    limits = rules.coverage
    if pct is None or pct < limits.census_below_pct:
        return "census"
    stale_pct = stale_share_pct(fresh, stale) or 0.0
    if was_ok and stale_pct > limits.degraded_stale_pct:
        _log.warning("hl_coverage_degraded", pct=pct, stale_pct=round(stale_pct, 2),
                     limit_pct=limits.degraded_stale_pct, stale_n=len(stale))  # fmt: skip
        return "degraded"
    return "warming" if pct < limits.ok_min_pct else "ok"


def build_coverage(
    fresh: Sequence[TrackedPosition],
    stale: Sequence[TrackedPosition],
    ctx: HlCtx | None,
    *,
    hot_n: int,
    universe_n: int,
    was_ok: bool,
    rules: HlCalcRules,
) -> HlCoverage:
    """覆盖率（分子分母都是双边口径）。

    - `pct = Σ|size_base| ÷ ctx.oi_base × 100`，只算新鲜仓位；`ctx` 为 None 或 OI 不为正时
      `pct`、`oi_usd_m`、`tracked_usd_m` 为 null、状态 `census`。超过 100 原样输出并记告警日志。
    - 名义额一律按 `ctx.mark_price` 重算。
    - `liq_px_missing_pct`：名义额 ≥ `liq_map.min_pos_usd` 的新鲜仓位里，强平价为空的名义额占比；
      没有达到门槛的仓位、或没有标记价时为 null。
    - 状态：`pct < census_below_pct` → census；`< ok_min_pct` → warming；否则 ok。其中 `was_ok` 且
      过期名义额 ÷（新鲜 + 过期名义额）> `degraded_stale_pct`% 时，非 census 一律为 degraded。

    Args:
        fresh, stale: `split_fresh` 的两部分。
        was_ok: 见 `HlBlockInputs.was_ok`。
    """
    pct = _coverage_pct(fresh, ctx)
    tracked_usd_m = oi_usd_m = missing_pct = None
    if ctx is not None:
        missing_pct = _liq_px_missing_pct(fresh, ctx.mark_price, rules.liq_map.min_pos_usd)
    if ctx is not None and pct is not None:
        tracked_usd_m = usd_m(math.fsum(notional(r.position, ctx.mark_price) for r in fresh))
        oi_usd_m = usd_m(ctx.oi_base * ctx.mark_price)
        if pct > _FULL_PCT:
            _log.warning("hl_coverage_over_100", pct=pct, tracked_n=len(fresh),
                         oi_base=ctx.oi_base)  # fmt: skip
    return HlCoverage(
        pct=pct,
        tracked_usd_m=tracked_usd_m,
        oi_usd_m=oi_usd_m,
        oi_basis="two_sided",
        tracked_n=len(fresh),
        hot_n=hot_n,
        stale_n=len(stale),
        universe_n=universe_n,
        liq_px_missing_pct=missing_pct,
        state=_state(pct, fresh, stale, was_ok, rules),
    )


def build_agg_sample(
    fresh: Sequence[TrackedPosition], ctx: HlCtx | None, *, symbol: str, now_ms: int
) -> HlAggSample:
    """每分钟落库的一行汇总；`ts_ms` 取 `now_ms` 所在整分钟。"""
    positions = [r.position for r in fresh]
    return HlAggSample(
        ts_ms=now_ms // _MINUTE_MS * _MINUTE_MS,
        symbol=symbol,
        long_base=total_size(p for p in positions if p.side == "long"),
        short_base=total_size(p for p in positions if p.side == "short"),
        tracked_n=len(positions),
        coverage_pct=_coverage_pct(fresh, ctx),
        mark_price=None if ctx is None else ctx.mark_price,
        oi_base=None if ctx is None else ctx.oi_base,
    )
