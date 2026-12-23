"""vp.vp_levels：成交量摊分、POC、价值区（规格 3.3）。"""

from __future__ import annotations

import math

import pytest

from market.calc._vp_profile import build_histogram, value_area
from market.calc.vp import vp_levels
from market.domain import Bar1m


def _bar(low: float, high: float, vol: float, open_ms: int = 0) -> Bar1m:
    return Bar1m(
        venue="binance",
        market="perp",
        symbol="BTC",
        open_ms=open_ms,
        open=low,
        high=high,
        low=low,
        close=high,
        vol_base=vol,
    )


# 手算小例子（档宽 10）：
#   A: [100, 129.99] 量 30 → 档 10/11/12 各 10
#   B: [110, 119]    量 50 → 档 11
#   C: [130, 130]    量 5  → 档 13（low == high 全记一档）
#   D: [90, 99]      量 5  → 档 9
# 直方图 {9:5, 10:10, 11:60, 12:10, 13:5}，总量 90，POC = 档 11（110）。
# 70% = 63：POC 60 不够，两邻各 10 并列取低的（档 10）→ 70 ≥ 63，价值区 = 档 10..11 → [100, 120]。
HAND_BARS = (
    _bar(100.0, 129.99, 30.0),
    _bar(110.0, 119.0, 50.0),
    _bar(130.0, 130.0, 5.0),
    _bar(90.0, 99.0, 5.0),
)


def test_histogram_spreads_volume_evenly_over_covered_bins() -> None:
    hist = build_histogram(HAND_BARS, 10.0)
    assert hist == pytest.approx({9: 5.0, 10: 10.0, 11: 60.0, 12: 10.0, 13: 5.0})


@pytest.mark.parametrize("bin_usd", [10.0, 25.0, 50.0, 7.5])
def test_histogram_conserves_total_volume(bin_usd: float) -> None:
    bars = [
        _bar(60_000.0 + 13.7 * i, 60_000.0 + 13.7 * i + (i % 9) * 11.3, 0.37 * (i % 5 + 1))
        for i in range(500)
    ]
    hist = build_histogram(bars, bin_usd)
    assert math.fsum(hist.values()) == pytest.approx(math.fsum(b.vol_base for b in bars))


def test_hand_example_poc_and_value_area() -> None:
    levels = vp_levels(HAND_BARS, 10.0, 70.0, 105.0)
    assert levels is not None
    assert (levels.val, levels.poc, levels.vah) == (100.0, 110.0, 120.0)
    assert levels.bin_usd == 10.0
    assert levels.volume_btc == pytest.approx(90.0)
    assert levels.va_rel == "inside"


def test_bar_order_does_not_matter() -> None:
    assert vp_levels(HAND_BARS, 10.0, 70.0, None) == vp_levels(HAND_BARS[::-1], 10.0, 70.0, None)


@pytest.mark.parametrize(
    ("price", "expected"),
    [(120.01, "above"), (120.0, "inside"), (100.0, "inside"), (99.99, "below"), (None, None)],
)
def test_va_rel(price: float | None, expected: str | None) -> None:
    levels = vp_levels(HAND_BARS, 10.0, 70.0, price)
    assert levels is not None
    assert levels.va_rel == expected


def test_empty_or_zero_volume_is_none() -> None:
    assert vp_levels((), 10.0, 70.0, 100.0) is None
    assert vp_levels((_bar(100.0, 110.0, 0.0),), 10.0, 70.0, 100.0) is None


def test_malformed_bars_are_ignored() -> None:
    bad = (_bar(120.0, 110.0, 5.0), _bar(-5.0, 10.0, 5.0), _bar(100.0, 100.0, -1.0))
    assert vp_levels(bad, 10.0, 70.0, None) is None
    levels = vp_levels((*bad, _bar(100.0, 100.0, 2.0)), 10.0, 70.0, None)
    assert levels is not None
    assert levels.volume_btc == pytest.approx(2.0)


def test_poc_at_zero_price_bin_is_none() -> None:
    # 价格低于一个档宽时 POC 的档下沿价为 0，契约不允许 → 视为档宽配置不当，不输出。
    assert vp_levels((_bar(1.0, 2.0, 5.0),), 10.0, 70.0, None) is None


def test_poc_tie_prefers_bin_nearest_centre_then_lower() -> None:
    # 档 10、12、14 并列最大，分布中心为档 12。
    bars = (_bar(100.0, 100.0, 5.0), _bar(120.0, 120.0, 5.0), _bar(140.0, 140.0, 5.0))
    levels = vp_levels(bars, 10.0, 30.0, None)
    assert levels is not None
    assert levels.poc == 120.0
    # 档 10、11 并列，中心在两者之间 → 取低的。
    two = vp_levels((_bar(100.0, 100.0, 5.0), _bar(110.0, 110.0, 5.0)), 10.0, 30.0, None)
    assert two is not None
    assert two.poc == 100.0


def test_value_area_takes_larger_neighbour_and_crosses_empty_bins() -> None:
    # 直方图 {10:1, 11:10, 12:0(空), 13:6}：POC 档 11；先并档 12(0) 还是档 10(1)？取大的 → 档 10，
    # 累计 11 < 70%×17=11.9 → 再并档 12(0) → 仍不够 → 并档 13 → 17。
    bars = (_bar(100.0, 100.0, 1.0), _bar(110.0, 110.0, 10.0), _bar(130.0, 130.0, 6.0))
    levels = vp_levels(bars, 10.0, 70.0, None)
    assert levels is not None
    assert (levels.val, levels.poc, levels.vah) == (100.0, 110.0, 140.0)


def test_value_area_100_pct_covers_everything() -> None:
    levels = vp_levels(HAND_BARS, 10.0, 100.0, None)
    assert levels is not None
    assert (levels.val, levels.vah) == (90.0, 140.0)


@pytest.mark.parametrize("seed", range(8))
@pytest.mark.parametrize("pct", [50.0, 70.0, 90.0])
def test_value_area_covers_target_with_minimal_expansion(seed: int, pct: float) -> None:
    bars = [
        _bar(
            50_000.0 + ((i * 37 + seed * 101) % 400) * 5.0,
            50_000.0 + ((i * 37 + seed * 101) % 400) * 5.0 + ((i * 7 + seed) % 13) * 9.0,
            1.0 + ((i * 11 + seed * 3) % 17),
        )
        for i in range(300)
    ]
    hist = build_histogram(bars, 25.0)
    total = math.fsum(hist.values())
    levels = vp_levels(bars, 25.0, pct, None)
    assert levels is not None
    lo, hi = round(levels.val / 25.0), round(levels.vah / 25.0) - 1
    poc = round(levels.poc / 25.0)
    assert hist[poc] == max(hist.values())
    assert lo <= poc <= hi
    inside = math.fsum(v for k, v in hist.items() if lo <= k <= hi)
    assert inside >= total * pct / 100 - 1e-9
    # 最小扩展：最后并入的一档必是两端之一，去掉它就不到目标。
    without_lo = inside - hist.get(lo, 0.0)
    without_hi = inside - hist.get(hi, 0.0)
    assert lo == hi or min(without_lo, without_hi) < total * pct / 100
    assert value_area(hist, poc, pct) == (lo, hi)
