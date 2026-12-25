"""`hl_positions` 块的组装（规格 9.1）。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from chain.calc.hl._units import HOUR_MS
from chain.calc.hl.cost_bands import (
    cost_bands_with_history,
    flow_window_watched,
    hide_unwatched_flows,
)
from chain.calc.hl.coverage import build_coverage, split_fresh
from chain.calc.hl.group_flow import with_flows
from chain.calc.hl.liq_map import build_liq_map
from chain.calc.hl.liquidation import to_liq_event
from chain.calc.hl.quadrants import build_quadrants, build_tag_groups, net_upnl_pct
from chain.calc.hl.types import HlBlockInputs
from chain.domain import HlLiqEventRow, SourceHealth, TrackedPosition
from chain.rules import FreshnessRules, HlCalcRules, ProfileRules
from common.logging import get_logger
from contract import (
    CostBand,
    DataHealth,
    HlCoverage,
    HlLiqEvent,
    HlPositionsBlock,
    LiqMap,
    PnlQuadrant,
)

__all__ = ["build_hl_block"]

_log = get_logger(__name__)


def _liq_events(
    rows: Sequence[HlLiqEventRow], now_ms: int, rules: HlCalcRules
) -> tuple[HlLiqEvent, ...]:
    since_ms = now_ms - rules.events.window_h * HOUR_MS
    events = [
        to_liq_event(row) for row in rows if row.status == "confirmed" and row.ts_ms >= since_ms
    ]
    return tuple(sorted(events, key=lambda e: (-e.ts_ms, e.id))[: rules.events.max_liq])


@dataclass(frozen=True, slots=True)
class _Maps:
    """覆盖率不够（census）时整体不出的四项。"""

    liq_map: LiqMap | None = None
    quadrants: tuple[PnlQuadrant, ...] | None = None
    net_upnl_pct: float | None = None
    cost_bands: tuple[CostBand, ...] | None = None


def _maps(
    inputs: HlBlockInputs,
    fresh: Sequence[TrackedPosition],
    coverage: HlCoverage,
    rules: HlCalcRules,
) -> _Maps:
    if inputs.ctx is None or coverage.state == "census":
        return _Maps()
    mark = inputs.ctx.mark_price
    seen_since_ms = inputs.now_ms - inputs.cohort_max_age_h * HOUR_MS
    bands = cost_bands_with_history(
        fresh,
        mark,
        inputs.cohorts,
        inputs.changes,
        last_known={
            cur.address: cur.position for cur in inputs.cohort_last if cur.ts_ms >= seen_since_ms
        },
        max_unknown_pct=inputs.cohort_max_unknown_pct,
        now_ms=inputs.now_ms,
        rules=rules,
    )
    return _Maps(
        liq_map=build_liq_map(fresh, mark, coverage.pct, rules),
        quadrants=build_quadrants(fresh, mark, rules.cost_band.width_usd),
        net_upnl_pct=net_upnl_pct(fresh, mark),
        cost_bands=hide_unwatched_flows(
            bands, inputs.watched_since_ms, now_ms=inputs.now_ms, rules=rules
        ),
    )


def _health(source: SourceHealth) -> DataHealth:
    return DataHealth(
        source=source.source,
        ok=source.ok,
        last_ok_ms=source.last_ok_ms,
        latency_ms=source.latency_ms,
        error=source.error,
    )


def build_hl_block(
    inputs: HlBlockInputs,
    rules: HlCalcRules,
    profile_rules: ProfileRules,
    freshness: FreshnessRules,
) -> HlPositionsBlock:
    """组装整个块（纯函数）。

    `coverage.state` 为 census 时四项地图类字段全部为 null；warming 时只有磁力为 null；
    `tags` 与两个事件列表照常给，`tags` 里的净变化与现价带的加减仓只在窗口算得出时有值。`price` 取
    `ctx.mark_price`。`liq_events` 只含 confirmed，至多 `events.max_liq` 条、早于
    `events.window_h` 小时的不要；`profile_rule_version` 取 `profile_rules.rule_version`。
    """
    now_ms = inputs.now_ms
    fresh, stale = split_fresh(inputs.positions, now_ms, freshness)
    coverage = build_coverage(
        fresh, stale, inputs.ctx, hot_n=inputs.hot_n, universe_n=inputs.universe_n,
        was_ok=inputs.was_ok, rules=rules,
    )  # fmt: skip
    price = None if inputs.ctx is None else inputs.ctx.mark_price
    maps = _maps(inputs, fresh, coverage, rules)
    _log.info("hl_block_built", state=coverage.state, coverage_pct=coverage.pct, price=price,
              fresh_n=len(fresh), stale_n=len(stale), smart_n=len(inputs.smart_events),
              liq_px_missing_pct=coverage.liq_px_missing_pct,
              band_flow_known=flow_window_watched(inputs.watched_since_ms, now_ms, rules.cost_band),
              watched_since_ms=inputs.watched_since_ms)  # fmt: skip
    return HlPositionsBlock(
        symbol=inputs.symbol,
        price=price,
        as_of_ms=now_ms,
        rule_version=rules.rule_version,
        profile_rule_version=profile_rules.rule_version,
        coverage=coverage,
        liq_map=maps.liq_map,
        quadrants=maps.quadrants,
        net_upnl_pct=maps.net_upnl_pct,
        cost_bands=maps.cost_bands,
        tags=with_flows(build_tag_groups(fresh, price), inputs.group_flows),
        smart_events=inputs.smart_events,
        liq_events=_liq_events(inputs.liq_events, now_ms, rules),
        attributions=inputs.attributions,
        data_health=tuple(_health(source) for source in inputs.health),
    )
