"""被追踪大户足迹、大额成交与强平泳道。"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import pytest

from chain.calc.panorama.footprints import build_big, build_hl
from chain.calc.panorama.grid import Grid, build_grid
from chain.calc.panorama.lanes import LiqLanes, build_liq_lanes
from chain.domain import BigTradeCell, CexVenue, LiqMinute, TakerSide, TradeTier
from chain.testing import NOW_MS

from .helpers import MIN, liq, rules, tracked

GRID = build_grid(rules().views[1], NOW_MS)
LAST = NOW_MS - 5 * MIN
MIN_POS = 1_000_000.0
HALF_HOURS = build_grid(rules().views[3], NOW_MS)
"""24 小时视图：每列 30 分钟，一所时九成正好是 27 分钟。"""


def _lanes(
    rows: Iterable[LiqMinute] | None, venues: Sequence[CexVenue] = ("bybit",), grid: Grid = GRID
) -> LiqLanes:
    return build_liq_lanes(rows, venues, grid, 4, min_cover_pct=90.0)


@pytest.mark.parametrize(
    ("side", "size", "prev", "flow"),
    [
        ("buy", 20.0, 0.0, (20.0, 0.0, 0.0, 0.0)),
        ("buy", 5.0, 20.0, (5.0, 0.0, 0.0, 0.0)),
        ("sell", 5.0, 20.0, (0.0, 5.0, 0.0, 0.0)),
        ("sell", 20.0, 20.0, (0.0, 20.0, 0.0, 0.0)),
        ("sell", 50.0, 20.0, (0.0, 20.0, 30.0, 0.0)),
        ("sell", 20.0, 0.0, (0.0, 0.0, 20.0, 0.0)),
        ("buy", 5.0, -20.0, (0.0, 0.0, 0.0, 5.0)),
        ("buy", 35.0, -20.0, (15.0, 0.0, 0.0, 20.0)),
    ],
)
def test_each_action_lands_in_its_component(
    side: TakerSide, size: float, prev: float, flow: tuple[float, ...]
) -> None:
    cells = build_hl([tracked(LAST, side, size, prev)], GRID, MIN_POS, 4)
    assert cells == ((47, 97_000.0, *flow),)


def test_threshold_checks_the_position_before_and_after() -> None:
    small = tracked(LAST, "buy", 1.0, 5.0)
    closing = tracked(LAST, "sell", 10.4, 10.4, tid=2)
    growing = tracked(LAST, "buy", 6.0, 5.0, tid=3)
    cells = build_hl([small, closing, growing], GRID, MIN_POS, 4)
    assert cells == ((47, 97_000.0, 6.0, 10.4, 0.0, 0.0),)


def test_rounding_noise_does_not_become_a_flip() -> None:
    cells = build_hl([tracked(LAST, "sell", 30.3, 10.1 + 20.2)], GRID, MIN_POS, 4)
    assert cells == ((47, 97_000.0, 0.0, 30.3, 0.0, 0.0),)


def test_trades_outside_the_view_are_ignored() -> None:
    rows = [tracked(GRID.start_ms - 1, "buy", 20.0, 0.0), tracked(NOW_MS, "buy", 20.0, 0.0)]
    assert build_hl(rows, GRID, MIN_POS, 4) == ()


def _big(
    open_ms: int, px: float, tier: TradeTier, buy: float, sell: float, venue: CexVenue = "binance"
) -> BigTradeCell:
    return BigTradeCell(venue, "BTC", open_ms, px, tier, buy, sell, 1)


def test_big_cells_merge_venues_minutes_and_fine_bins_but_not_tiers() -> None:
    rows = [
        _big(LAST, 97_000.0, 1, 2.0, 0.0),
        _big(LAST + MIN, 97_150.0, 1, 1.0, 3.0, "okx"),
        _big(LAST, 97_200.0, 1, 1.0, 0.0),
        _big(LAST, 97_050.0, 3, 0.0, 12.0),
        _big(NOW_MS, 97_050.0, 3, 0.0, 99.0),
    ]
    cells = build_big(rows, ("binance", "okx"), GRID, 4)
    assert sorted(cells) == [
        (47, 97_000.0, 1, 3.0, 3.0),
        (47, 97_000.0, 3, 0.0, 12.0),
        (47, 97_200.0, 1, 1.0, 0.0),
    ]
    assert all(isinstance(c[2], int) for c in cells)


def test_disabled_venues_do_not_contribute() -> None:
    rows = [_big(LAST, 97_000.0, 1, 2.0, 0.0, "okx")]
    assert build_big(rows, ("binance",), GRID, 4) == ()
    lanes = _lanes([liq(LAST, 1e6, 0.0, venue="bybit")], ("binance",))
    assert lanes.long_usd_m == (None,) * 48


def test_liquidations_are_summed_in_millions() -> None:
    rows = [
        *(liq(LAST + i * MIN, 1_250_000.0, 0.0) for i in range(5)),
        *(liq(LAST + i * MIN, 250_000.0, 100_000.0, venue="binance") for i in range(5)),
    ]
    lanes = _lanes(rows, ("binance", "bybit"))
    assert lanes.long_usd_m[47] == 7.5
    assert lanes.short_usd_m[47] == 0.5
    assert lanes.long_usd_m[:47] == (None,) * 47
    assert lanes.lower_bound is False


@pytest.mark.parametrize(
    "rows",
    [
        [liq(LAST + i * MIN, 1.0, 1.0, lower_bound=True) for i in range(5)],
        [liq(LAST + i * MIN, 1.0, 1.0, complete=i != 2) for i in range(5)],
        [liq(LAST + i * MIN, 1.0, 1.0) for i in range(4)],
    ],
    ids=["抽样流", "断流", "缺分钟"],
)
def test_incomplete_streams_are_lower_bounds(rows: list[LiqMinute]) -> None:
    lanes = _lanes(rows)
    assert lanes.lower_bound is True


def test_quiet_minutes_are_zero_and_missing_source_is_null() -> None:
    quiet = [liq(LAST + i * MIN, 0.0, 0.0) for i in range(5)]
    assert _lanes(quiet).long_usd_m[47] == 0.0
    sources: tuple[list[LiqMinute] | None, ...] = (None, [])
    for source in sources:
        lanes = _lanes(source)
        assert lanes.long_usd_m == lanes.short_usd_m == (None,) * 48
        assert lanes.lower_bound is None


def _half_hour(
    whole: int, long_usd: float = 0.0, *, broken: int = 0, venue: CexVenue = "bybit"
) -> list[LiqMinute]:
    """最后一列里前 `whole` 分钟收全、紧接着 `broken` 分钟断流；金额都记在第一分钟。"""
    start = HALF_HOURS.end_ms - HALF_HOURS.col_ms
    return [
        liq(start + i * MIN, long_usd if i == 0 else 0.0, 0.0, venue=venue, complete=i < whole)
        for i in range(whole + broken)
    ]


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        (_half_hour(30), 0.0),
        (_half_hour(27), 0.0),
        (_half_hour(26), None),
        (_half_hour(26, broken=4), None),
        (_half_hour(0, broken=30), None),
    ],
    ids=["收全", "刚好九成", "差一分钟到九成", "行齐但断过流", "整列断流"],
)
def test_zero_is_only_claimed_for_columns_that_were_mostly_collected(
    rows: list[LiqMinute], expected: float | None
) -> None:
    """断流的分钟照样有一行、金额是 0：按收全的分钟数算，不到九成就不能说「没有强平」。"""
    lanes = _lanes(rows, grid=HALF_HOURS)
    assert lanes.long_usd_m[-1] == expected
    assert lanes.short_usd_m[-1] == expected


@pytest.mark.parametrize("rows", [_half_hour(5, 3.2e6), _half_hour(1, 3.2e6, broken=29)])
def test_known_liquidations_survive_an_incomplete_column(rows: list[LiqMinute]) -> None:
    """收到的强平是真的，藏掉就把行情最急的那一列抹了：照给，是下限；没收到的那一侧才是不知道。"""
    lanes = _lanes(rows, grid=HALF_HOURS)
    assert (lanes.long_usd_m[-1], lanes.short_usd_m[-1]) == (3.2, None)
    assert lanes.lower_bound is True


def test_a_venue_missing_from_a_column_leaves_it_incomplete() -> None:
    """分母按视图里有数据的场所算：一所整列没有，另一所的 0 代表不了合计。"""
    both: tuple[CexVenue, ...] = ("binance", "bybit")
    earlier = liq(HALF_HOURS.start_ms, 0.0, 0.0, venue="binance")
    alone = _lanes([earlier, *_half_hour(30)], both, HALF_HOURS)
    assert alone.long_usd_m[-1] is None
    full = _lanes([*_half_hour(30), *_half_hour(30, venue="binance")], both, HALF_HOURS)
    assert full.long_usd_m[-1] == 0.0
    # 整个视图里都没有的场所不算进分母：它本来就没接
    assert _lanes(_half_hour(30), both, HALF_HOURS).long_usd_m[-1] == 0.0
