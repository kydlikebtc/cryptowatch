"""整块组装：六个视图、跨层一致、无未来函数、与契约样例对拍。"""

from __future__ import annotations

from dataclasses import replace
from itertools import pairwise
from typing import Any, Final

import pytest

from chain.calc.panorama import PanoramaInputs, build_panorama_block
from chain.domain import BigTradeCell, CexVenue, LiqMinute, MktBar1m, OiPoint
from chain.testing import NOW_MS, assert_no_full_address, make_oi_points
from contract import PANORAMA_VIEWS, PanoramaBlock, canonical_json
from contract.samples.chain_path import MINUTES, PathBar, oi_points, path_bars
from contract.samples.data import GENERATED_MS
from contract.samples.panorama_sample import build_panorama_block as build_sample

from .helpers import (
    MIN,
    PERP,
    SPOT,
    column_sums,
    inputs,
    liq,
    naive_candles,
    rules,
    tracked,
    view,
    walk_bars,
)

RULES = rules()
DAYS7 = 7 * 1_440
VENUES: Final[tuple[CexVenue, ...]] = ("binance", "bybit", "okx")


def _full_inputs(**overrides: Any) -> PanoramaInputs:
    """七天各类数据都有的输入；时间窗与运行时的约定一致（多一个 5 分钟桶）。"""
    start_ms = NOW_MS - (DAYS7 + 5) * MIN
    steps = DAYS7 // 5 + 2
    waves = [80_000 + 60 * ((i * 7) % 13) + i for i in range(steps)]
    fine_from = steps - 5 * 288
    okx = (
        *make_oi_points("okx", NOW_MS - 7 * 86_400_000, waves[1::12], res="1h"),
        *make_oi_points("okx", start_ms + fine_from * 5 * MIN, waves[fine_from:]),
    )
    fields: dict[str, Any] = {
        "bars": {PERP: walk_bars(DAYS7 + 5), SPOT: walk_bars(DAYS7 + 5, market="spot", seed=4)},
        "oi": {
            "binance": make_oi_points("binance", start_ms, waves),
            "bybit": make_oi_points("bybit", start_ms, waves[::-1]),
            "okx": tuple(sorted(okx, key=lambda p: p.ts_ms)),
        },
        "venues": VENUES,
        "tracked_trades": tuple(
            tracked(NOW_MS - i * 11 * MIN - 1, "buy" if i % 3 else "sell", 12.0, 15.0, tid=i)
            for i in range(900, -1, -1)
        ),
        "liq_minutes": tuple(
            liq(NOW_MS - i * MIN, 1_000.0 * (i % 5), 500.0 * (i % 3)) for i in range(3_000, 0, -1)
        ),
        "big_cells": tuple(
            BigTradeCell("okx", "BTC", NOW_MS - i * MIN, 97_050.0, 1, 1.5, 0.5, 2)
            for i in range(2_000, 0, -1)
        ),
        "big_since_ms": NOW_MS - 2_000 * MIN,
        **overrides,
    }
    return inputs(**fields)


FULL = _full_inputs()
BLOCK = build_panorama_block(FULL, RULES)


def test_header_and_view_geometry_follow_the_rules() -> None:
    assert (BLOCK.symbol, BLOCK.as_of_ms) == ("BTC", NOW_MS)
    assert (BLOCK.rule_version, BLOCK.primary_venue) == (RULES.rule_version, PERP)
    assert tuple(v.id for v in BLOCK.views) == PANORAMA_VIEWS
    for got, want in zip(BLOCK.views, RULES.views, strict=True):
        assert (got.col_ms, got.cols, got.bin_usd) == (want.col_min * MIN, want.cols, want.bin_usd)
        assert got.start_ms + got.cols * got.col_ms == NOW_MS


@pytest.mark.parametrize("view_id", PANORAMA_VIEWS)
def test_candles_match_the_minute_bars(view_id: str) -> None:
    got = view(BLOCK, view_id)
    expected = naive_candles(FULL.bars[PERP], got.start_ms, got.col_ms, got.cols)
    assert [c[:5] for c in got.candles] == [c[:5] for c in expected]
    assert [c[5] for c in got.candles] == pytest.approx([c[5] for c in expected])


@pytest.mark.parametrize("view_id", PANORAMA_VIEWS)
def test_net_cells_add_up_to_the_cvd_lane(view_id: str) -> None:
    got = view(BLOCK, view_id)
    assert got.net is not None
    assert len(got.net.cells) < RULES.max_cells
    sums = column_sums(got.net.cells, lambda c: c[2])
    sizes = column_sums(got.net.cells, lambda c: abs(c[2]))
    for col, value in enumerate(got.lanes.cvd_btc):
        assert value is not None
        tolerance = 5e-4 * (sizes.get(col, 0.0) + abs(value)) + 1e-8
        assert abs(sums.get(col, 0.0) - value) <= tolerance


def test_a_stopped_flow_series_leaves_every_view() -> None:
    """现货停更 3 小时：六个视图都改成只用永续，来源也只写永续。"""
    bars = {PERP: FULL.bars[PERP], SPOT: FULL.bars[SPOT][:-180]}
    stopped = build_panorama_block(replace(FULL, bars=bars), RULES)
    perp_only = build_panorama_block(replace(FULL, bars={PERP: FULL.bars[PERP]}), RULES)
    for got, want in zip(stopped.views, perp_only.views, strict=True):
        assert got.net is not None
        assert got.net.venues_used == (PERP,)
        assert got.lanes.cvd_btc == want.lanes.cvd_btc
        assert got.quad == want.quad


def test_one_hour_view_has_no_oi_layers() -> None:
    hour = view(BLOCK, "1h")
    assert hour.quad is None
    assert hour.lanes.oi_btc == (None,) * 60
    for other in BLOCK.views[1:]:
        assert other.quad is not None
        assert other.lanes.oi_btc.count(None) == 0


def test_quad_cells_and_unknown_share_cover_all_oi_changes() -> None:
    week = view(BLOCK, "7d")
    assert week.quad is not None
    assert week.quad.unknown_pct is not None
    known = sum(sum(c[2:]) for c in week.quad.cells)
    day = view(BLOCK, "24h")
    assert day.quad is not None
    binance = {p.ts_ms: p.oi_base for v in VENUES for p in FULL.oi[v] if v == "binance"}
    bybit = {p.ts_ms: p.oi_base for p in FULL.oi["bybit"]}
    okx = {p.ts_ms: p.oi_base for p in FULL.oi["okx"] if p.res == "5m"}
    total = 0.0
    for left in range(day.start_ms, NOW_MS, 5 * MIN):
        right = left + 5 * MIN
        total += abs(sum(s[right] - s[left] for s in (binance, bybit, okx)))
    shown = sum(sum(c[2:]) for c in day.quad.cells)
    assert day.quad.unknown_pct is not None
    assert shown == pytest.approx(total * (1 - day.quad.unknown_pct / 100), rel=2e-3)
    assert known > shown


def test_layers_without_a_source_are_null() -> None:
    empty = build_panorama_block(
        inputs(tracked_trades=None, liq_minutes=None, venues=VENUES), RULES
    )
    for got in empty.views:
        assert got.candles == ()
        assert (got.net, got.quad, got.hl, got.big) == (None, None, None, None)
        lanes = got.lanes
        nulls = (None,) * got.cols
        assert lanes.cvd_btc == lanes.oi_btc == nulls
        assert lanes.liq_long_usd_m == lanes.liq_short_usd_m == nulls
        assert lanes.liq_lower_bound is None


def test_one_missing_venue_hides_the_oi_total() -> None:
    partial: dict[CexVenue, tuple[OiPoint, ...]] = {k: v for k, v in FULL.oi.items() if k != "okx"}
    block = build_panorama_block(replace(FULL, oi=partial), RULES)
    assert all(v.quad is None and set(v.lanes.oi_btc) == {None} for v in block.views)
    two = build_panorama_block(replace(FULL, oi=partial, venues=("binance", "bybit")), RULES)
    assert all(v.quad is not None for v in two.views[1:])


@pytest.mark.parametrize(
    ("since_ms", "present"),
    [
        (None, ()),
        (NOW_MS, ()),
        (NOW_MS - 30 * MIN, PANORAMA_VIEWS),
        (NOW_MS - 10 * 86_400_000, PANORAMA_VIEWS),
    ],
)
def test_big_layer_depends_on_when_collection_started(
    since_ms: int | None, present: tuple[str, ...]
) -> None:
    block = build_panorama_block(replace(FULL, big_since_ms=since_ms), RULES)
    layers = {v.id: v.big for v in block.views}
    assert tuple(k for k, layer in layers.items() if layer is not None) == present
    for layer in layers.values():
        if layer is not None:
            assert layer.since_ms == since_ms
            assert layer.tiers_usd == RULES.big.tiers_usd


def test_open_columns_never_show_up() -> None:
    later = replace(FULL, now_ms=NOW_MS + 4 * MIN + 59_999)
    block = build_panorama_block(later, RULES)
    for got in block.views[1:]:
        assert got.start_ms + got.cols * got.col_ms == NOW_MS
        assert got.model_dump() == view(BLOCK, got.id).model_dump()


@pytest.mark.parametrize("ago_min", [3, 67, 1_501])
def test_later_data_does_not_change_an_earlier_block(ago_min: int) -> None:
    now_ms = NOW_MS - ago_min * MIN + 17_000

    def bars(rows: tuple[MktBar1m, ...]) -> tuple[MktBar1m, ...]:
        return tuple(b for b in rows if b.open_ms + MIN <= now_ms)

    def oi(rows: tuple[OiPoint, ...]) -> tuple[OiPoint, ...]:
        return tuple(p for p in rows if p.ts_ms <= now_ms)

    def liqs(rows: tuple[LiqMinute, ...] | None) -> tuple[LiqMinute, ...]:
        return tuple(m for m in rows or () if m.open_ms + MIN <= now_ms)

    truncated = replace(
        FULL,
        now_ms=now_ms,
        bars={k: bars(v) for k, v in FULL.bars.items()},
        oi={k: oi(v) for k, v in FULL.oi.items()},
        liq_minutes=liqs(FULL.liq_minutes),
        tracked_trades=tuple(t for t in FULL.tracked_trades or () if t.ts_ms <= now_ms),
        big_cells=tuple(c for c in FULL.big_cells if c.open_ms + MIN <= now_ms),
    )
    full = build_panorama_block(replace(FULL, now_ms=now_ms), RULES)
    assert canonical_json(full) == canonical_json(build_panorama_block(truncated, RULES))


def test_same_inputs_give_identical_bytes() -> None:
    assert canonical_json(build_panorama_block(_full_inputs(), RULES)) == canonical_json(BLOCK)
    assert_no_full_address(BLOCK)


def test_cells_are_capped_per_layer_and_view() -> None:
    block = build_panorama_block(FULL, rules(max_cells=50))
    for got, whole in zip(block.views, BLOCK.views, strict=True):
        assert got.net is not None
        assert whole.net is not None
        assert len(got.net.cells) == 50
        floor = min(abs(c[2]) for c in got.net.cells)
        dropped = set(whole.net.cells) - set(got.net.cells)
        assert max(abs(c[2]) for c in dropped) <= floor
        assert got.lanes == whole.lanes


def test_liquidation_lanes_share_the_cover_threshold_with_the_net_lanes() -> None:
    """24 小时视图一列 30 分钟：最后一列断流 4 分钟、没收到强平，能不能写 0 只看这个门槛。"""
    quiet = tuple(
        liq(NOW_MS - i * MIN, 0.0, 0.0, complete=not 3 <= i < 7) for i in range(120, 0, -1)
    )
    for pct, last in ((90.0, None), (86.0, 0.0)):
        block = build_panorama_block(replace(FULL, liq_minutes=quiet, net_min_cover_pct=pct), RULES)
        lanes = view(block, "24h").lanes
        assert (lanes.liq_long_usd_m[-1], lanes.liq_short_usd_m[-1]) == (last, last)
        assert lanes.liq_long_usd_m[-2] == 0.0
        assert lanes.liq_lower_bound is True


def _sample_inputs() -> PanoramaInputs:
    """把契约样例的行情底座当输入：样例的净量没有拆现货，全部放在永续序列上。"""
    bars = tuple(
        MktBar1m("binance", "perp", "BTC", b.open_ms, b.open, b.high, b.low, b.close, b.vol,
                 (b.vol + b.net) / 2, (b.vol - b.net) / 2)
        for b in path_bars()
    )  # fmt: skip
    return inputs(
        now_ms=GENERATED_MS,
        bars={PERP: bars},
        oi={"binance": tuple(OiPoint("binance", "BTC", t, v, v, "5m") for t, v in oi_points())},
        liq_minutes=tuple(
            liq(b.open_ms, b.liq_long_m * 1e6, b.liq_short_m * 1e6, venue="binance",
                lower_bound=True)
            for b in path_bars()
        ),
    )  # fmt: skip


def _flat_slots() -> set[int]:
    """样例里价格没动、净量为负的 5 分钟桶。"""
    slots: dict[int, list[PathBar]] = {}
    for b in path_bars():
        slots.setdefault(b.open_ms - b.open_ms % (5 * MIN), []).append(b)
    return {
        start
        for start, group in slots.items()
        if group[-1].close == group[0].open and sum(b.net for b in group) <= 0
    }


@pytest.mark.parametrize("view_id", PANORAMA_VIEWS)
def test_reproduces_the_contract_sample(view_id: str) -> None:
    assert len(path_bars()) == MINUTES
    sample: PanoramaBlock = build_sample()
    got, want = view(build_panorama_block(_sample_inputs(), RULES), view_id), view(sample, view_id)
    assert got.start_ms == want.start_ms
    assert [c[:5] for c in got.candles] == [c[:5] for c in want.candles]
    assert [c[5] for c in got.candles] == pytest.approx([c[5] for c in want.candles], abs=1e-3)
    assert got.lanes.cvd_btc == pytest.approx(want.lanes.cvd_btc, rel=1e-3)
    assert got.lanes.liq_long_usd_m == pytest.approx(want.lanes.liq_long_usd_m, rel=1e-3)
    assert got.lanes.liq_short_usd_m == pytest.approx(want.lanes.liq_short_usd_m, rel=1e-3)
    assert got.net is not None
    assert want.net is not None
    want_net = {c[:2]: c[2] for c in want.net.cells if c[2]}
    assert {c[:2]: c[2] for c in got.net.cells} == pytest.approx(want_net, rel=2e-3)
    if want.quad is None:
        assert got.quad is None
        return
    assert got.quad is not None
    # 样例把「价格没动」当成下跌；按 P1 的定义它是方向不明，所以这些桶从已知移到不明。
    end_ms = want.start_ms + want.cols * want.col_ms
    changes = {
        left: abs(after - before)
        for (left, before), (_, after) in pairwise(oi_points())
        if want.start_ms <= left < end_ms
    }
    flat = _flat_slots()
    moved = {
        (left - want.start_ms) // want.col_ms: v for left, v in changes.items() if left in flat
    }
    extra = sum(moved.values()) / sum(changes.values()) * 100
    assert want.quad.unknown_pct is not None
    assert got.quad.unknown_pct == pytest.approx(want.quad.unknown_pct + extra, abs=0.011)
    want_quad = {c[:2]: c[2:] for c in want.quad.cells if c[0] not in moved}
    got_quad = {c[:2]: c[2:] for c in got.quad.cells if c[0] not in moved}
    assert got_quad.keys() == want_quad.keys()
    for key, values in got_quad.items():
        assert values == pytest.approx(want_quad[key], rel=1e-3)
