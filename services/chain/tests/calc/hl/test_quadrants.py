"""盈亏四象限、整体浮盈亏、群体持仓。"""

from __future__ import annotations

import pytest

from chain.calc.hl import build_quadrants, build_tag_groups, net_upnl_pct
from contract import HL_GROUPS, QUADRANT_IDS

from .support import PRICE, tracked

BAND = 1_000.0


def test_quadrants_reprice_unrealized_at_the_mark() -> None:
    rows = [
        tracked(1, 10.0, 95_000.0), tracked(2, 5.0, 99_000.0),
        tracked(3, -4.0, 99_500.0), tracked(4, -1.0, 96_000.0),
    ]  # fmt: skip
    built = build_quadrants(rows, PRICE, BAND)
    assert tuple(q.id for q in built) == QUADRANT_IDS
    by_id = {q.id: q for q in built}
    assert by_id["long_profit"].upnl_usd_m == round(10 * (PRICE - 95_000) / 1e6, 3)
    assert by_id["long_underwater"].upnl_usd_m == round(5 * (PRICE - 99_000) / 1e6, 3)
    assert by_id["short_profit"].upnl_usd_m == round(4 * (99_500 - PRICE) / 1e6, 3)
    assert by_id["short_underwater"].upnl_usd_m == round(1 * (96_000 - PRICE) / 1e6, 3)
    assert [q.n for q in built] == [1, 1, 1, 1]
    assert [q.share_pct for q in built] == [50.0, 25.0, 20.0, 5.0]
    assert by_id["long_profit"].ntl_usd_m == round(10 * PRICE / 1e6, 3)


def test_entry_equal_to_price_counts_as_profit() -> None:
    built = build_quadrants([tracked(1, 1.0, PRICE), tracked(2, -1.0, PRICE)], PRICE, BAND)
    assert [q.n for q in built] == [1, 0, 1, 0]


def test_top_band_is_the_heaviest_and_ties_take_the_lower() -> None:
    rows = [
        tracked(1, 3.0, 94_100.0), tracked(2, 3.0, 94_900.0), tracked(3, 5.0, 92_500.0),
        tracked(4, -2.0, 99_100.0), tracked(5, -2.0, 98_500.0),
    ]  # fmt: skip
    built = build_quadrants(rows, PRICE, BAND)
    assert built[0].top_band_lo == 94_000.0
    assert built[2].top_band_lo == 98_000.0


def test_empty_quadrants_are_zero_and_share_is_null_without_positions() -> None:
    for quadrant in build_quadrants([], PRICE, BAND):
        assert (quadrant.n, quadrant.ntl_usd_m, quadrant.upnl_usd_m) == (0, 0, 0)
        assert (quadrant.share_pct, quadrant.top_band_lo) == (None, None)
    one = build_quadrants([tracked(1, 1.0, 95_000.0)], PRICE, BAND)
    assert [q.share_pct for q in one] == [100.0, 0.0, 0.0, 0.0]
    assert one[1].top_band_lo is None


def test_net_upnl_pct() -> None:
    rows = [tracked(1, 10.0, 95_000.0), tracked(2, -10.0, 95_000.0), tracked(3, 5.0, 97_000.0)]
    expected = 5 * (PRICE - 97_000) / (25 * PRICE) * 100
    assert net_upnl_pct(rows, PRICE) == round(expected, 4)
    assert net_upnl_pct([], PRICE) is None


def test_tag_groups_have_five_fixed_rows_with_overlapping_whales() -> None:
    rows = [
        tracked(1, 10.0, tag="smart"), tracked(2, -4.0, tag="smart", is_whale=True),
        tracked(3, 1.0, tag="weak"), tracked(4, 200.0, tag=None, is_whale=True),
        tracked(5, 7.0, tag=None),
    ]  # fmt: skip
    groups = build_tag_groups(rows, PRICE)
    assert tuple(g.tag for g in groups) == HL_GROUPS

    def usd_m(btc: float) -> float:
        return round(btc * PRICE / 1e6, 3)

    assert {g.tag: (g.n, g.long_usd_m, g.short_usd_m) for g in groups} == {
        "smart": (2, usd_m(10), usd_m(4)),
        "weak": (1, usd_m(1), 0),
        "mm": (0, 0, 0),
        "neutral": (0, 0, 0),
        "whale": (2, usd_m(200), usd_m(4)),
    }


def test_tag_groups_without_price_use_the_reported_notional() -> None:
    row = tracked(1, 10.0, tag="mm")
    (mm,) = (g for g in build_tag_groups([row], None) if g.tag == "mm")
    assert mm.long_usd_m == pytest.approx(row.position.position_usd / 1e6, abs=1e-3)


def test_tag_group_sides_by_hand() -> None:
    """现价 97,405。多头 10 枚 @95,000、30 枚 @99,000：均价 98,000，浮盈亏
    24,050 − 47,850 = −23,800 美元，2 户里 1 户浮盈；空头 4 枚 @99,405：浮盈 8,000 美元。
    """
    rows = [
        tracked(1, 10.0, 95_000.0, tag="smart"), tracked(2, 30.0, 99_000.0, tag="smart"),
        tracked(3, -4.0, 99_405.0, tag="smart"), tracked(4, 1.0, 10.0, tag="weak"),
    ]  # fmt: skip
    smart = build_tag_groups(rows, PRICE)[0]
    assert (smart.n, smart.long_n, smart.short_n) == (3, 2, 1)
    assert (smart.long_avg_px, smart.short_avg_px) == (98_000.0, 99_405.0)
    assert (smart.long_upnl_usd_m, smart.short_upnl_usd_m) == (-0.024, 0.008)
    assert (smart.long_win_pct, smart.short_win_pct) == (50.0, 100.0)
    assert (smart.flow_1h, smart.flow_24h) == (None, None)


def test_tag_group_side_without_holders_has_no_average() -> None:
    weak = build_tag_groups([tracked(1, -2.0, 90_000.0, tag="weak")], PRICE)[1]
    assert (weak.long_n, weak.long_avg_px, weak.long_win_pct) == (0, None, None)
    assert (weak.long_usd_m, weak.long_upnl_usd_m) == (0, 0)
    assert (weak.short_n, weak.short_win_pct) == (1, 0.0)
    mm = build_tag_groups([], PRICE)[2]
    assert (mm.n, mm.long_n, mm.short_n) == (0, 0, 0)
    assert (mm.short_avg_px, mm.short_win_pct) == (None, None)


def test_entry_equal_to_price_counts_as_winning_on_both_sides() -> None:
    rows = [tracked(1, 1.0, PRICE, tag="mm"), tracked(2, -1.0, PRICE, tag="mm")]
    mm = build_tag_groups(rows, PRICE)[2]
    assert (mm.long_win_pct, mm.short_win_pct) == (100.0, 100.0)
    assert (mm.long_upnl_usd_m, mm.short_upnl_usd_m) == (0, 0)


def test_without_a_price_the_average_stays_but_pnl_is_unknown() -> None:
    mm = build_tag_groups([tracked(1, 10.0, 95_000.0, tag="mm")], None)[2]
    assert (mm.long_n, mm.long_avg_px) == (1, 95_000.0)
    assert (mm.long_upnl_usd_m, mm.long_win_pct, mm.short_win_pct) == (None, None, None)
