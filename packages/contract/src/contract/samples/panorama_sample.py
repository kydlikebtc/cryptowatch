"""P3 样例：panorama 块。六个视图都由 `chain_path` 的同一段 1 分钟行情聚合而来，所以跨视图自洽。"""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import pairwise
from typing import Final

from contract.chain_base import PositionSide
from contract.panorama import (
    BigCell,
    BigLayer,
    Candle,
    EntrySide,
    HlCell,
    HlEntryGap,
    HlEntryStats,
    HlLayer,
    NetCell,
    NetLayer,
    PanoramaBlock,
    PanoramaLanes,
    PanoramaView,
    PanoramaViewId,
    QuadCell,
    QuadLayer,
)
from contract.samples import chain_data as cd
from contract.samples import terminal_data as td
from contract.samples.chain_path import MINUTE_MS, PathBar, bar_at, oi_points, path_bars, typical
from contract.samples.data import GENERATED_MS

_SIG: Final = 4
_OI_STEP_MS: Final = 5 * MINUTE_MS
_NET_SERIES: Final = ("binance.perp", "binance.spot")
_LIVE_BAR: Final = (6.5, 9.0, 14.2)
"""未收盘那一根：（最高比现价高多少，最低比现价低多少，成交量）。"""
# 视图 → (列宽分钟, 列数, 价格桶)
_VIEWS: Final[dict[PanoramaViewId, tuple[int, int, float]]] = {
    "1h": (1, 60, 200.0), "4h": (5, 48, 200.0), "12h": (15, 48, 250.0),
    "24h": (30, 48, 250.0), "72h": (60, 72, 500.0), "7d": (120, 84, 500.0),
}  # fmt: skip


@dataclass(frozen=True, slots=True)
class _Grid:
    col_ms: int
    cols: int
    start_ms: int
    bin_usd: float

    def col(self, ts_ms: int) -> int:
        return (ts_ms - self.start_ms) // self.col_ms

    def bin(self, price: float) -> float:
        return math.floor(price / self.bin_usd) * self.bin_usd

    def has(self, ts_ms: int) -> bool:
        return 0 <= self.col(ts_ms) < self.cols


def sig4(value: float) -> float:
    """保留 4 位有效数字。"""
    if value == 0:
        return 0.0
    return round(value, _SIG - 1 - math.floor(math.log10(abs(value))))


def _candles(bars: list[PathBar], grid: _Grid) -> tuple[Candle, ...]:
    rows: list[Candle] = []
    for col in range(grid.cols):
        group = [b for b in bars if grid.col(b.open_ms) == col]
        rows.append(
            (
                grid.start_ms + col * grid.col_ms,
                group[0].open,
                max(b.high for b in group),
                min(b.low for b in group),
                group[-1].close,
                round(sum(b.vol for b in group), 3),
            )
        )
    return tuple(rows)


def _bins_between(low: float, high: float, grid: _Grid) -> list[float]:
    first, last = grid.bin(low), grid.bin(high)
    return [first + i * grid.bin_usd for i in range(round((last - first) / grid.bin_usd) + 1)]


def _net_cells(bars: list[PathBar], grid: _Grid) -> tuple[NetCell, ...]:
    acc: dict[tuple[int, float], float] = {}
    for bar in bars:
        covered = _bins_between(bar.low, bar.high, grid)
        for px in covered:
            key = (grid.col(bar.open_ms), px)
            acc[key] = acc.get(key, 0.0) + bar.net / len(covered)
    return tuple((col, px, sig4(net)) for (col, px), net in sorted(acc.items()))


def _oi_steps(grid: _Grid) -> Iterator[tuple[int, float, list[PathBar]]]:
    """`(5 分钟桶起点, ΔOI, 桶内 1 分钟条)`，只含落在视图里的。"""
    bars = {b.open_ms: b for b in path_bars()}
    points = oi_points()
    for (start_ms, before), (_, after) in pairwise(points):
        if grid.has(start_ms):
            yield (
                start_ms,
                after - before,
                [bars[start_ms + i * MINUTE_MS] for i in range(_OI_STEP_MS // MINUTE_MS)],
            )


def _quad(grid: _Grid) -> QuadLayer:
    acc: dict[tuple[int, float], list[float]] = {}
    total = unknown = 0.0
    for start_ms, delta, group in _oi_steps(grid):
        total += abs(delta)
        price_up = group[-1].close > group[0].open
        if price_up != (sum(b.net for b in group) > 0):
            unknown += abs(delta)
            continue
        # 价↑OI↑ 开多 0、价↓OI↓ 平多 1、价↓OI↑ 开空 2、价↑OI↓ 平空 3
        slot = (0 if delta > 0 else 3) if price_up else (2 if delta > 0 else 1)
        high, low = max(b.high for b in group), min(b.low for b in group)
        px = grid.bin((high + low + group[-1].close) / 3)
        acc.setdefault((grid.col(start_ms), px), [0.0] * 4)[slot] += abs(delta)
    cells: tuple[QuadCell, ...] = tuple(
        (col, px, sig4(v[0]), sig4(v[1]), sig4(v[2]), sig4(v[3]))
        for (col, px), v in sorted(acc.items())
    )
    return QuadLayer(unknown_pct=round(unknown / total * 100, 2) if total else None, cells=cells)


def _hl_flows() -> Iterable[tuple[int, float, tuple[float, float, float, float]]]:
    """`(ts_ms, price, (多加, 多减, 空加, 空减))`：样例动向与强平事件里达到门槛的成交。"""
    for seed in cd.MOVE_SEEDS:
        price = typical(bar_at(seed.ago_min))
        grow = seed.action in ("open", "add", "flip")
        after = seed.pos_btc
        before = after - seed.delta_btc if grow else after + seed.delta_btc
        if max(abs(before), after) * price < cd.HL_FOOTPRINT_MIN_USD:
            continue
        old = abs(before) if seed.action == "flip" else 0.0
        new = seed.delta_btc - old
        if seed.side == "long":
            flow = (new, 0.0, 0.0, old) if grow else (0.0, new, 0.0, 0.0)
        else:
            flow = (0.0, old, new, 0.0) if grow else (0.0, 0.0, 0.0, new)
        yield cd.event_ms(seed.ago_min), price, flow
    for _, ago_min, side, size, *_ in cd.LIQ_SEEDS:
        flow = (0.0, size, 0.0, 0.0) if side == "long" else (0.0, 0.0, 0.0, size)
        yield cd.event_ms(ago_min), typical(bar_at(ago_min)), flow


def _hl(grid: _Grid) -> HlLayer:
    acc: dict[tuple[int, float], list[float]] = {}
    for ts_ms, price, flow in _hl_flows():
        if grid.has(ts_ms):
            slot = acc.setdefault((grid.col(ts_ms), grid.bin(price)), [0.0] * 4)
            acc[(grid.col(ts_ms), grid.bin(price))] = [
                a + b for a, b in zip(slot, flow, strict=True)
            ]
    cells: tuple[HlCell, ...] = tuple(
        (col, px, sig4(v[0]), sig4(v[1]), sig4(v[2]), sig4(v[3]))
        for (col, px), v in sorted(acc.items())
    )
    return HlLayer(min_pos_usd=cd.HL_FOOTPRINT_MIN_USD, cells=cells)


def _entries() -> Iterator[tuple[int, int, PositionSide, float, float]]:
    """`(ts_ms, 地址序号, 方向, 加仓数量, 成交价)`：全部加仓，含反手后新开的一侧，不设门槛。"""
    for move in cd.MOVE_SEEDS:
        if move.action in ("open", "add", "flip"):
            added = move.pos_btc if move.action == "flip" else move.delta_btc
            price = typical(bar_at(move.ago_min))
            yield cd.event_ms(move.ago_min), move.address, move.side, added, price
    for address, ago_min, side, added in cd.ENTRY_SEEDS:
        yield cd.event_ms(ago_min), address, side, added, typical(bar_at(ago_min))


def _entry_side(grid: _Grid, side: PositionSide) -> EntrySide | None:
    rows = [
        (address, added, price)
        for ts_ms, address, entry_side, added, price in _entries()
        if entry_side == side and grid.has(ts_ms)
    ]
    holders = len({address for address, _, _ in rows})
    if holders < cd.ENTRY_MIN_N:
        return None
    total = sum(added for _, added, _ in rows)
    direction = 1 if side == "long" else -1
    trapped = sum(added for _, added, price in rows if (price - cd.HL_MARK) * direction > 0)
    return EntrySide(
        avg_px=round(sum(added * price for _, added, price in rows) / total, 1),
        add_btc=round(total, 3),
        trapped_usd_m=round(trapped * cd.HL_MARK / 1e6, 3),
        n=holders,
    )


def _hl_entry(grid: _Grid) -> tuple[HlEntryStats | None, HlEntryGap | None]:
    """加仓统计；样例里 HL 一直在线，两侧户数都不够是唯一会没有统计的原因。"""
    long, short = _entry_side(grid, "long"), _entry_side(grid, "short")
    if long is None and short is None:
        return None, "few_addresses"
    first_ms = min(cd.minute_ms(ts_ms) for ts_ms, *_ in _entries())
    stats = HlEntryStats(
        ref_px=cd.HL_MARK,
        long=long,
        short=short,
        since_ms=max(grid.start_ms, first_ms),
        min_addresses=cd.ENTRY_MIN_N,
    )
    return stats, None


def _live_candle(grid: _Grid) -> Candle | None:
    """刚开盘的那一列。1 分钟列没有更细的已收盘条可合成，恒为 None。

    样例时刻正好落在各视图的列边界上，真实数据这时还合不出这一根；放一根只走了很短一段的，
    让页面与回放有得画。
    """
    if grid.col_ms <= MINUTE_MS:
        return None
    high, low, volume = _LIVE_BAR
    end_ms = grid.start_ms + grid.cols * grid.col_ms
    return (end_ms, td.PRICE, td.PRICE + high, td.PRICE - low, td.PRICE, volume)


def _big(grid: _Grid) -> BigLayer:
    acc: dict[tuple[int, float, int], tuple[float, float]] = {}
    for ago_min, tier, buy, sell in cd.BIG_SEEDS:
        ts_ms = cd.ago_min_ms(ago_min)
        if grid.has(ts_ms):
            key = (grid.col(ts_ms), grid.bin(typical(bar_at(ago_min))), tier)
            old = acc.get(key, (0.0, 0.0))
            acc[key] = (old[0] + buy, old[1] + sell)
    cells: tuple[BigCell, ...] = tuple(
        (col, px, tier, sig4(buy), sig4(sell))
        for (col, px, tier), (buy, sell) in sorted(acc.items())
    )
    since_ms = cd.ago_min_ms(cd.BIG_SINCE_H * 60)
    return BigLayer(tiers_usd=cd.BIG_TIERS_USD, since_ms=since_ms, cells=cells)


def _lanes(bars: list[PathBar], grid: _Grid, *, with_oi: bool) -> PanoramaLanes:
    net, liq_long, liq_short = ([0.0] * grid.cols for _ in range(3))
    for bar in bars:
        col = grid.col(bar.open_ms)
        net[col] += bar.net
        liq_long[col] += bar.liq_long_m
        liq_short[col] += bar.liq_short_m
    oi = dict(oi_points()) if with_oi else {}
    return PanoramaLanes(
        cvd_btc=tuple(sig4(v) for v in net),
        oi_btc=tuple(oi.get(grid.start_ms + (c + 1) * grid.col_ms) for c in range(grid.cols)),
        liq_long_usd_m=tuple(sig4(v) for v in liq_long),
        liq_short_usd_m=tuple(sig4(v) for v in liq_short),
        liq_lower_bound=True,
    )


def _view(view_id: PanoramaViewId) -> PanoramaView:
    minutes, cols, bin_usd = _VIEWS[view_id]
    col_ms = minutes * MINUTE_MS
    grid = _Grid(col_ms, cols, GENERATED_MS - cols * col_ms, bin_usd)
    bars = [b for b in path_bars() if grid.has(b.open_ms)]
    has_oi = col_ms >= _OI_STEP_MS
    hl_entry, hl_entry_gap = _hl_entry(grid)
    return PanoramaView(
        id=view_id,
        col_ms=col_ms,
        cols=cols,
        start_ms=grid.start_ms,
        bin_usd=bin_usd,
        candles=_candles(bars, grid),
        net=NetLayer(venues_used=_NET_SERIES, cells=_net_cells(bars, grid)),
        quad=_quad(grid) if has_oi else None,
        hl=_hl(grid),
        big=_big(grid),
        lanes=_lanes(bars, grid, with_oi=has_oi),
        live_candle=_live_candle(grid),
        hl_entry=hl_entry,
        hl_entry_gap=hl_entry_gap,
    )


def build_panorama_block() -> PanoramaBlock:
    """样例 panorama 块 payload：六个视图，`1h` 没有四象限层与 OI 泳道，大额成交只有近 36 小时。"""
    return PanoramaBlock(
        symbol=td.SYMBOL,
        as_of_ms=GENERATED_MS,
        rule_version=cd.PANORAMA_VERSION,
        primary_venue=_NET_SERIES[0],
        views=tuple(_view(view_id) for view_id in _VIEWS),
    )
