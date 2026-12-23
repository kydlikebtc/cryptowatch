"""K 线聚合：与笨办法逐根一致、只含写全的已收盘列、缺列不补。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from chain.calc.panorama.candles import build_candles
from chain.calc.panorama.grid import build_grid
from chain.calc.panorama.series import load_series
from chain.testing import NOW_MS

from .helpers import MIN, PERP, bar, inputs, naive_candles, rules, walk_bars

VIEWS = rules().views
BARS = walk_bars(7 * 1_440 + 5)


def _candles(
    bars: tuple[object, ...], view_index: int, now_ms: int = NOW_MS
) -> list[tuple[float, ...]]:
    grid = build_grid(VIEWS[view_index], now_ms)
    series = load_series(inputs(bars={PERP: bars}, now_ms=now_ms), PERP)
    return [tuple(c) for c in build_candles(series, grid)]


@pytest.mark.parametrize("index", range(6))
@pytest.mark.parametrize("offset_min", [0, 3])
def test_every_candle_matches_the_naive_aggregation(index: int, offset_min: int) -> None:
    now_ms = NOW_MS - offset_min * MIN + 20_000
    grid = build_grid(VIEWS[index], now_ms)
    expected = naive_candles(BARS, grid.start_ms, grid.col_ms, grid.cols)
    actual = _candles(BARS, index, now_ms)
    assert len(actual) == grid.cols
    assert [c[:5] for c in actual] == [c[:5] for c in expected]
    assert [c[5] for c in actual] == pytest.approx([c[5] for c in expected])


def test_one_minute_view_repeats_the_source_bars() -> None:
    source = BARS[-60:]
    assert _candles(BARS, 0) == [
        (b.open_ms, b.open, b.high, b.low, b.close, b.vol_base) for b in source
    ]


def test_column_without_bars_is_absent() -> None:
    kept = tuple(b for b in BARS if not NOW_MS - 15 * MIN <= b.open_ms < NOW_MS - 10 * MIN)
    times = [c[0] for c in _candles(kept, 1)]
    assert len(times) == 47
    assert NOW_MS - 15 * MIN not in times


def test_partial_gap_inside_history_aggregates_what_exists() -> None:
    gap_ms = NOW_MS - 13 * MIN
    kept = tuple(b for b in BARS if b.open_ms != gap_ms)
    grid = build_grid(VIEWS[1], NOW_MS)
    assert _candles(kept, 1) == [
        pytest.approx(c) for c in naive_candles(kept, grid.start_ms, grid.col_ms, grid.cols)
    ]


def test_last_column_waits_until_its_bars_are_all_stored() -> None:
    lagging = BARS[:-1]
    assert _candles(lagging, 1)[-1][0] == NOW_MS - 10 * MIN
    assert _candles(lagging, 0)[-1][0] == NOW_MS - 2 * MIN


def test_open_bar_is_ignored() -> None:
    running = bar(NOW_MS, (1.0, 1.0, 1.0, 1.0))
    assert _candles((*BARS, running), 0, NOW_MS + 30_000) == _candles(BARS, 0)


def test_illegal_prices_are_skipped() -> None:
    broken = replace(BARS[-3], low=0.0)
    inverted = replace(BARS[-2], high=BARS[-2].low - 1)
    times = [c[0] for c in _candles((*BARS[:-3], broken, inverted, BARS[-1]), 0)]
    assert BARS[-3].open_ms not in times
    assert BARS[-2].open_ms not in times
    assert BARS[-1].open_ms in times


def test_missing_series_has_no_candles() -> None:
    series = load_series(inputs(), PERP)
    assert build_candles(series, build_grid(VIEWS[0], NOW_MS)) == ()
