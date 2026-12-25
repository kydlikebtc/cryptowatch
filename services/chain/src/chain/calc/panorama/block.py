"""`panorama` 块的组装（规格第 8 节 / 9.4）。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from chain.calc.panorama.candles import build_candles, build_live_candle
from chain.calc.panorama.cells import RawCell, cap_cells, fit_cap, top_cells
from chain.calc.panorama.entries import build_entry_stats
from chain.calc.panorama.footprints import build_big, build_hl
from chain.calc.panorama.grid import MINUTE_MS, Grid, build_grid
from chain.calc.panorama.lanes import build_liq_lanes
from chain.calc.panorama.net import build_net
from chain.calc.panorama.oi import combine, merge_points, oi_lane, slot_deltas
from chain.calc.panorama.quad import QuadSlot, build_quad, build_slots, slot_volumes
from chain.calc.panorama.series import Series, align_flows, load_series
from chain.calc.panorama.types import PanoramaInputs
from chain.rules import PanoramaRules
from common.logging import get_logger
from contract import PanoramaBlock, canonical_json
from contract.base import FrozenModel
from contract.panorama import (
    BigLayer,
    Candle,
    HlEntryGap,
    HlEntryStats,
    HlLayer,
    NetLayer,
    PanoramaLanes,
    PanoramaView,
    QuadLayer,
)

__all__ = ["ViewParts", "build_panorama_block", "fit_to_budget"]

_log = get_logger(__name__)

# 规则里的体积上限针对上报的整块；给信封（块名、版本、哈希、时刻）留出的字节数。
_ENVELOPE_RESERVE_BYTES: Final = 512


@dataclass(frozen=True, slots=True)
class _Sources:
    """六个视图共用的中间结果，只算一次。"""

    primary: Series
    flows: tuple[Series, ...]
    oi_totals: Mapping[int, float]
    slots: tuple[QuadSlot, ...]


@dataclass(frozen=True, slots=True)
class ViewParts:
    """一个视图的全部内容；`cells` 是层名 → 按大小降序、已按单元上限裁剪的单元，缺的层没有键。"""

    grid: Grid
    candles: tuple[Candle, ...]
    lanes: PanoramaLanes
    venues_used: tuple[str, ...]
    unknown_pct: float | None
    cells: Mapping[str, tuple[RawCell, ...]]
    live_candle: Candle | None = None
    hl_entry: HlEntryStats | None = None
    hl_entry_gap: HlEntryGap | None = None


def _load_sources(inputs: PanoramaInputs, rules: PanoramaRules) -> _Sources:
    primary = load_series(inputs, rules.primary.key)
    flows = align_flows(
        [load_series(inputs, ref.key) for ref in rules.net_series],
        max_lag_ms=inputs.net_max_lag_ms,
    )
    primary_volumes = slot_volumes(primary)
    points, deltas = [], []
    for venue in inputs.venues:
        known = merge_points(inputs.oi.get(venue, ()), inputs.now_ms)
        # 分摊 1 小时 ΔOI 优先用该所自己的成交量；输入里没有该所的条就借主序列的成交量分布。
        volumes = slot_volumes(load_series(inputs, f"{venue}.perp")) or primary_volumes
        points.append(known)
        deltas.append(slot_deltas(known, volumes))
        if not known:
            _log.debug("panorama_oi_missing", venue=venue, now_ms=inputs.now_ms)
    slots = build_slots(primary, flows, combine(deltas))
    return _Sources(primary, flows, combine(points), slots)


def _build_parts(
    grid: Grid, sources: _Sources, inputs: PanoramaInputs, rules: PanoramaRules
) -> ViewParts:
    digits = rules.sig_digits
    has_oi = grid.col_ms >= rules.quad_min_col_min * MINUTE_MS
    net = build_net(sources.flows, grid, digits, min_cover_pct=inputs.net_min_cover_pct)
    quad = build_quad(sources.slots, grid, digits) if has_oi else None
    liq = build_liq_lanes(
        inputs.liq_minutes, inputs.venues, grid, digits, min_cover_pct=inputs.net_min_cover_pct
    )
    layers: dict[str, tuple[RawCell, ...]] = {}
    if net.venues_used:
        layers["net"] = net.cells
    if quad is not None:
        layers["quad"] = quad.cells
    if inputs.tracked_trades is not None:
        layers["hl"] = build_hl(inputs.tracked_trades, grid, rules.hl.min_pos_usd, digits)
    if inputs.big_since_ms is not None and inputs.big_since_ms < grid.end_ms:
        layers["big"] = build_big(inputs.big_cells, inputs.venues, grid, digits)
    lanes = PanoramaLanes(
        cvd_btc=net.cvd,
        oi_btc=oi_lane(sources.oi_totals if has_oi else {}, grid, digits),
        liq_long_usd_m=liq.long_usd_m,
        liq_short_usd_m=liq.short_usd_m,
        liq_lower_bound=liq.lower_bound,
    )
    capped = {
        name: cap_cells(cells, rules.max_cells, view=grid.id, layer=name)
        for name, cells in layers.items()
    }
    hl_entry, hl_entry_gap = _entry_stats(grid, inputs, rules)
    return ViewParts(
        grid=grid,
        candles=build_candles(sources.primary, grid),
        lanes=lanes,
        venues_used=net.venues_used,
        unknown_pct=None if quad is None else quad.unknown_pct,
        cells=capped,
        live_candle=build_live_candle(sources.primary, grid, inputs.now_ms, inputs.net_max_lag_ms),
        hl_entry=hl_entry,
        hl_entry_gap=hl_entry_gap,
    )


def _entry_stats(
    grid: Grid, inputs: PanoramaInputs, rules: PanoramaRules
) -> tuple[HlEntryStats | None, HlEntryGap | None]:
    """加仓统计，或没有它的原因。HL 停用时标记价也一定没有，先判停用。"""
    if inputs.entries is None:
        return None, "source_off"
    if inputs.hl_mark_px is None:
        return None, "mark_stale"
    stats = build_entry_stats(
        inputs.entries, grid, inputs.hl_mark_px, rules.hl.entry_min_addresses, rules.sig_digits,
        covered_ms=inputs.entries_since_ms,
    )  # fmt: skip
    return stats, "few_addresses" if stats is None else None


def _layer_models(
    parts: ViewParts, inputs: PanoramaInputs, rules: PanoramaRules, cap: int
) -> dict[str, Any]:
    """层名 → 契约子模型；没有数据的层为 None。"""
    fields: dict[str, dict[str, Any]] = {
        "net": {"venues_used": parts.venues_used},
        "quad": {"unknown_pct": parts.unknown_pct},
        "hl": {"min_pos_usd": rules.hl.min_pos_usd},
        "big": {"tiers_usd": rules.big.tiers_usd, "since_ms": inputs.big_since_ms},
    }
    models: dict[str, type[FrozenModel]] = {
        "net": NetLayer,
        "quad": QuadLayer,
        "hl": HlLayer,
        "big": BigLayer,
    }
    return {
        name: model.model_validate({**fields[name], "cells": top_cells(parts.cells[name], cap)})
        if name in parts.cells
        else None
        for name, model in models.items()
    }


def _assemble(
    views: Sequence[ViewParts], inputs: PanoramaInputs, rules: PanoramaRules, cap: int
) -> PanoramaBlock:
    """组块；每层只留最大的 `cap` 个单元。"""
    return PanoramaBlock(
        symbol=inputs.symbol,
        as_of_ms=inputs.now_ms,
        rule_version=rules.rule_version,
        primary_venue=rules.primary.key,
        views=tuple(
            PanoramaView(
                id=parts.grid.id,
                col_ms=parts.grid.col_ms,
                cols=parts.grid.cols,
                start_ms=parts.grid.start_ms,
                bin_usd=parts.grid.bin_usd,
                candles=parts.candles,
                lanes=parts.lanes,
                live_candle=parts.live_candle,
                hl_entry=parts.hl_entry,
                hl_entry_gap=parts.hl_entry_gap,
                **_layer_models(parts, inputs, rules, cap),
            )
            for parts in views
        ),
    )


def _size(block: PanoramaBlock) -> int:
    return len(canonical_json(block).encode("utf-8"))


def fit_to_budget(
    views: Sequence[ViewParts], inputs: PanoramaInputs, rules: PanoramaRules
) -> PanoramaBlock:
    """组块并保证体积：超出时所有层共用一个更小的单元上限，K 线与泳道不动。"""
    block = _assemble(views, inputs, rules, rules.max_cells)
    limit = rules.max_bytes - _ENVELOPE_RESERVE_BYTES
    size = _size(block)
    if size <= limit:
        _log.debug("panorama_built", symbol=inputs.symbol, now_ms=inputs.now_ms, bytes=size)
        return block
    fixed = _size(_assemble(views, inputs, rules, 0))
    cap = fit_cap([cells for parts in views for cells in parts.cells.values()], limit - fixed)
    _log.warning("panorama_over_budget", symbol=inputs.symbol, now_ms=inputs.now_ms, bytes=size,
                 max_bytes=rules.max_bytes, fixed_bytes=fixed, cap=cap)  # fmt: skip
    return _assemble(views, inputs, rules, cap)


def build_panorama_block(inputs: PanoramaInputs, rules: PanoramaRules) -> PanoramaBlock:
    """六个视图的 K 线、四层足迹与时间泳道（纯函数）。

    - 视图右边界 = `now_ms` 按列宽向下取整；左边界 = 右边界 − `cols × col_ms`。
    - 行情库还没写全的最后一列不出 K 线与净量（见 `series` 模块的「水位」）。
    - `net` 与 `lanes.cvd_btc` 用同一组序列、截到它们的共同水位：停更的序列整条不参与（也不在
      `venues_used` 里），任一参与序列在某列里的分钟不够时该列不出净量、CVD 为 null。
      没有触发单元上限的视图里，`net` 各列之和等于该列的 CVD（舍入误差内）。
    - `quad`：以 5 分钟为单位，ΔOI 取启用场所合计；价格方向用主序列，CVD 用同一组序列合计；
      判定用 `chain.calc.mathx.quadrant`。列宽小于 `quad_min_col_min`、或整个视图没有 ΔOI 时
      为 null。
    - `hl`：成交前或成交后名义额 ≥ `hl.min_pos_usd` 的成交，按成交价归桶；反手拆成旧方向的减与
      新方向的加。
    - `big`：视图窗口早于 `big_since_ms` 时照常给已有的部分，`since_ms` 告诉前端从哪里开始有数据；
      整个窗口都早于它则为 null。
    - `live_candle`：右边界那一列里已收盘的分钟条合成的一根，其余各层都不含这一列；行情落后超过
      `net_max_lag_ms` 时为 null，不拿旧数据当「当前」。
    - `hl_entry`：窗口内被追踪地址的加仓，不扣之后的减仓；户数不足 `hl.entry_min_addresses`
      的一侧为 null，两侧都不足时整项为 null。`since_ms` 是统计实际的起点：追踪开始得比视图左边界晚
      就取开始那一分钟；中途停机的空档不体现在里面。
    - `hl_entry_gap`：`hl_entry` 为 null 的原因，依次判断 HL 停用、没有新鲜的标记价、户数不足。
    - 每层超过 `max_cells` 时丢弃绝对值（各分量绝对值之和）最小的，并记日志（丢了几个）。
      之后整块仍超过 `max_bytes` 时，各层一起再降低上限直到放得下，同样记日志。
    - 数值保留 `sig_digits` 位有效数字；舍入后全为 0 的单元不输出。
    """
    sources = _load_sources(inputs, rules)
    grids = [build_grid(view, inputs.now_ms) for view in rules.views]
    views = [_build_parts(grid, sources, inputs, rules) for grid in grids]
    return fit_to_budget(views, inputs, rules)
