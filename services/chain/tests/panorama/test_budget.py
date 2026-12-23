"""体积预算：最坏输入下整块（含信封）不超过规则里的上限。"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Final

import pytest

from chain.calc.panorama import PanoramaInputs, build_panorama_block
from chain.calc.panorama.block import ViewParts, fit_to_budget
from chain.calc.panorama.candles import build_candles
from chain.calc.panorama.grid import Grid, build_grid
from chain.calc.panorama.series import Series
from chain.domain import BigTradeCell, HlTrackedTrade, MktBar1m, OiPoint, TradeTier
from chain.testing import NOW_MS, synthetic_address
from contract import PanoramaBlock, build_envelope, dump_envelope
from contract.panorama import PanoramaLanes

from .helpers import MIN, PERP, SPOT, bar, inputs, liq, rules

RULES = rules()
DAYS7 = 7 * 1_440
LOW, SPAN = 92_000.0, 14_000.0
TIERS: Final[tuple[TradeTier, ...]] = (1, 2, 3)
ADDRESS = synthetic_address(1)


def _wide_bars(market: str) -> tuple[MktBar1m, ...]:
    """每根条都覆盖 $14,000：任何视图的净量层都能填满 1,200 个单元。"""
    out = []
    for i in range(DAYS7, 0, -1):
        rise = 97_123.4 + (i % 61) * 1.3
        ohlc = (97_000.1, LOW + SPAN, LOW, rise if i % 2 else 96_877.7)
        out.append(bar(NOW_MS - i * MIN, ohlc, net=-431.7 + i % 863, vol=9_876.543, market=market))
    return tuple(out)


def _anchors() -> list[int]:
    """六个视图每一列的一个时刻。"""
    times = set()
    for v in RULES.views:
        times |= {NOW_MS - (c + 1) * v.col_min * MIN for c in range(v.cols)}
    return sorted(times)


def _busy_trades() -> tuple[HlTrackedTrade, ...]:
    """每一列 × 每个 $200 价格桶里，四种动作各一笔。"""
    out: list[HlTrackedTrade] = []
    sizes = (("buy", 12.34, 1_000.0), ("sell", 23.45, 1_000.0),
             ("sell", 34.56, -1_000.0), ("buy", 45.67, -1_000.0))  # fmt: skip
    for ts_ms in _anchors():
        for px in range(int(LOW), int(LOW + SPAN), 200):
            for side, size, prev in sizes:
                out.append(HlTrackedTrade(len(out), ADDRESS, "BTC", ts_ms, side, "add",  # type: ignore[arg-type]
                                          size, float(px), prev))  # fmt: skip
    return tuple(out)


@lru_cache(maxsize=1)
def _worst_inputs() -> PanoramaInputs:
    waves = [100_000 + 1_234.5 * ((i * 37) % 101) for i in range(DAYS7 // 5 + 1)]
    start_ms = NOW_MS - DAYS7 * MIN
    oi = tuple(
        OiPoint("binance", "BTC", start_ms + i * 5 * MIN, v, v, "5m") for i, v in enumerate(waves)
    )
    big = tuple(
        BigTradeCell("binance", "BTC", ts_ms, float(px), tier, 123.4, 234.5, 9)
        for ts_ms in _anchors()
        for px in range(int(LOW), int(LOW + SPAN), 200)
        for tier in TIERS
    )
    return inputs(
        bars={PERP: _wide_bars("perp"), SPOT: _wide_bars("spot")},
        oi={"binance": oi},
        tracked_trades=_busy_trades(),
        liq_minutes=tuple(liq(b.open_ms, 1.2345e6, 2.3456e6) for b in _wide_bars("perp")),
        big_cells=big,
        big_since_ms=start_ms,
    )


def _wire_bytes(block: PanoramaBlock) -> int:
    envelope = build_envelope("panorama", block, generated_ms=block.as_of_ms, cadence_s=60)
    return len(dump_envelope(envelope))


def test_worst_case_stays_within_the_budget(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="chain.calc.panorama"):
        block = build_panorama_block(_worst_inputs(), RULES)
    events = {r.getMessage(): r for r in caplog.records}
    capped = [r for r in caplog.records if r.getMessage() == "panorama_cells_capped"]
    full = {(r.ctx["view"], r.ctx["layer"]) for r in capped}  # type: ignore[attr-defined]
    assert full >= {(v.id, layer) for v in RULES.views for layer in ("net", "hl", "big")}

    size = _wire_bytes(block)
    assert size <= RULES.max_bytes
    assert size > RULES.max_bytes * 0.98, "预算应当用满，不许过度裁剪"
    over = events["panorama_over_budget"].ctx  # type: ignore[attr-defined]
    assert over["bytes"] > RULES.max_bytes
    for got in block.views:
        assert len(got.candles) == got.cols
        layers = (got.net, got.hl, got.big)
        assert {len(layer.cells) for layer in layers if layer is not None} == {over["cap"]}


def test_block_within_budget_is_left_alone(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="chain.calc.panorama"):
        build_panorama_block(inputs(bars={PERP: _wide_bars("perp")}), rules(max_cells=300))
    assert "panorama_over_budget" not in {r.getMessage() for r in caplog.records}


def test_candles_survive_even_an_impossible_budget() -> None:
    block = build_panorama_block(_worst_inputs(), rules(max_bytes=1_000))
    for got in block.views:
        assert len(got.candles) == got.cols
        assert got.net is not None
        assert got.net.cells == ()


def _packed(grid: Grid, width: int, *, tiers: int = 0) -> tuple[tuple[float, ...], ...]:
    """恰好 1,200 个单元，每个分量都不为 0、都占满 4 位有效数字。"""
    out: list[tuple[float, ...]] = []
    for i in range(RULES.max_cells):
        spot, tier = divmod(i, tiers) if tiers else (i, -1)
        row, col = divmod(spot, grid.cols)
        values = tuple(12.34 + i % 7 for _ in range(width))
        key = (col, grid.bin_px(400 + row))
        out.append((*key, tier + 1, *values) if tiers else (*key, *values))
    return tuple(out)


def test_literally_full_layers_are_trimmed_into_the_budget(
    caplog: pytest.LogCaptureFixture,
) -> None:
    source = inputs(big_since_ms=NOW_MS - DAYS7 * MIN)
    minute_bars = Series(PERP, _wide_bars("perp"), NOW_MS)
    views = []
    for rule in RULES.views:
        grid = build_grid(rule, NOW_MS)
        lane = (-1_234.0,) * grid.cols
        level = (1_234.0,) * grid.cols
        cells = {
            "net": _packed(grid, 1),
            "hl": _packed(grid, 4),
            "big": _packed(grid, 2, tiers=3),
        }
        if rule.col_min >= RULES.quad_min_col_min:
            cells["quad"] = _packed(grid, 4)
        lanes = PanoramaLanes(
            cvd_btc=lane, oi_btc=level, liq_long_usd_m=level, liq_short_usd_m=level,
            liq_lower_bound=True,
        )  # fmt: skip
        candles = build_candles(minute_bars, grid)
        views.append(ViewParts(grid, candles, lanes, (PERP, SPOT), 12.34, cells))
    with caplog.at_level(logging.WARNING, logger="chain.calc.panorama"):
        block = fit_to_budget(views, source, RULES)
    (record,) = [r for r in caplog.records if r.getMessage() == "panorama_over_budget"]
    over = record.ctx  # type: ignore[attr-defined]
    assert over["bytes"] > RULES.max_bytes
    assert RULES.max_bytes * 0.98 < _wire_bytes(block) <= RULES.max_bytes
    assert all(v.hl is not None and len(v.hl.cells) == over["cap"] for v in block.views)
