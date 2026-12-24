"""未收盘的那一根：用已收盘的分钟条合成，起点恒为网格右边界，没有可用数据时为空。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from chain.calc.panorama import build_panorama_block
from chain.calc.panorama.candles import build_live_candle
from chain.calc.panorama.grid import build_grid
from chain.calc.panorama.series import load_series
from chain.domain import MktBar1m
from chain.testing import NOW_MS
from contract import PANORAMA_VIEWS, PanoramaViewId
from contract.panorama import Candle

from .helpers import MIN, PERP, bar, inputs, rules, view, walk_bars

RULES = rules()
VIEWS = {v.id: v for v in RULES.views}
LAG_MS = 10 * MIN
OPEN_BARS = (
    bar(NOW_MS, (100.0, 108.0, 99.0, 104.0), vol=1.5),
    bar(NOW_MS + MIN, (104.0, 112.0, 103.0, 111.0), vol=2.25),
    bar(NOW_MS + 2 * MIN, (111.0, 111.5, 95.0, 97.0), vol=0.25),
)


def _live(bars: tuple[MktBar1m, ...], now_ms: int, view_id: PanoramaViewId = "4h") -> Candle | None:
    series = load_series(inputs(bars={PERP: bars}, now_ms=now_ms), PERP)
    return build_live_candle(series, build_grid(VIEWS[view_id], now_ms), now_ms, LAG_MS)


def test_folds_the_closed_minutes_of_the_running_column() -> None:
    """手算：开取第一根、收取最后一根、高低取极值、量相加；上一列的条不混进来。"""
    before = bar(NOW_MS - MIN, (90.0, 200.0, 50.0, 100.0), vol=9.0)
    live = _live((before, *OPEN_BARS), NOW_MS + 3 * MIN + 20_000)
    assert live == (NOW_MS, 100.0, 112.0, 95.0, 97.0, 4.0)


def test_a_minute_that_has_not_closed_is_left_out() -> None:
    assert _live(OPEN_BARS, NOW_MS + 2 * MIN + 59_999) == (NOW_MS, 100.0, 112.0, 99.0, 111.0, 3.75)


@pytest.mark.parametrize("elapsed_ms", [0, 1, MIN - 1])
def test_null_right_after_a_column_boundary(elapsed_ms: int) -> None:
    """刚跨过列边界，新的一列还没有任何一根走完。"""
    assert _live(walk_bars(60), NOW_MS + elapsed_ms) is None


def test_first_minute_closing_exactly_now_counts() -> None:
    assert _live(OPEN_BARS, NOW_MS + MIN) == (NOW_MS, 100.0, 108.0, 99.0, 104.0, 1.5)


def test_one_minute_view_never_has_one() -> None:
    for elapsed_ms in (0, MIN, 2 * MIN + 30_000):
        assert _live((*walk_bars(120), *OPEN_BARS), NOW_MS + elapsed_ms, "1h") is None


@pytest.mark.parametrize(("lag_ms", "present"), [(LAG_MS, True), (LAG_MS + 1, False)])
def test_stopped_series_is_not_shown_as_current(lag_ms: int, present: bool) -> None:
    """行情断了：最后一根收盘落后太久，就不能再当成「当前」。"""
    now_ms = NOW_MS + 3 * MIN + lag_ms
    assert (_live(OPEN_BARS, now_ms, "72h") is not None) is present


def test_missing_first_minute_folds_what_exists() -> None:
    assert _live(OPEN_BARS[1:], NOW_MS + 3 * MIN) == (NOW_MS, 104.0, 112.0, 95.0, 97.0, 2.5)


def test_clock_going_back_uses_the_earlier_column() -> None:
    """时钟往回跳：右边界跟着退回，当时还没走完的条不用。"""
    bars = (*walk_bars(120), *OPEN_BARS)
    live = _live(bars, NOW_MS - 2 * MIN)
    assert live is not None
    assert live[0] == NOW_MS - 5 * MIN
    assert live[4] == bars[-6].close


def test_empty_series_has_none() -> None:
    assert _live((), NOW_MS) is None


def test_block_carries_it_at_the_right_edge_of_every_wider_view() -> None:
    now_ms = NOW_MS + 3 * MIN + 5_000
    feed = inputs(bars={PERP: (*walk_bars(7 * 1_440 + 5), *OPEN_BARS)}, now_ms=now_ms)
    block = build_panorama_block(feed, RULES)
    earlier = build_panorama_block(replace(feed, now_ms=NOW_MS), RULES)
    assert view(block, "1h").live_candle is None
    for view_id in PANORAMA_VIEWS[1:]:
        got = view(block, view_id)
        assert got.live_candle == (NOW_MS, 100.0, 112.0, 95.0, 97.0, 4.0)
        # 其余各层仍只含已走完的列
        assert got.candles == view(earlier, view_id).candles
        assert got.net == view(earlier, view_id).net
