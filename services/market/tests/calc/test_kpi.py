"""KPI 条：Wilder ATR 手算对照与性质、MA55、Coinbase 溢价、痛点磁吸。"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from contract import DataHealth, ExpiryRow, OptionsBlock
from contract.samples import build_options_block
from market.calc.kpi import build_market_block, maxpain_pull, wilder_atr
from market.calc.types import MarketInputs
from market.domain import BarHtf, HtfInterval, SourceHealth
from market.rules import MarketRules

HOUR_MS = 3_600_000


def _bar(i: int, high: float, low: float, close: float, interval: HtfInterval = "1h") -> BarHtf:
    return BarHtf("binance", "perp", "BTC", interval, i * HOUR_MS, close, high, low, close, 1.0)


def _bars(rows: Sequence[tuple[float, float, float]], interval: HtfInterval = "1h") -> list[BarHtf]:
    return [_bar(i, *row, interval=interval) for i, row in enumerate(rows)]


HAND_ROWS = [(10, 8, 9), (11, 9, 10), (13, 10, 12), (12, 11, 11), (15, 11, 14)]


def test_wilder_atr_matches_hand_calculation() -> None:
    # TR: 2, 3, 1 → 首个 ATR = 2；下一根 TR = 4 → (2×2 + 4) ÷ 3 = 8/3。
    assert wilder_atr(_bars(HAND_ROWS[:4]), 3) == pytest.approx(2.0)
    assert wilder_atr(_bars(HAND_ROWS), 3) == pytest.approx(8 / 3)


def test_wilder_atr_true_range_uses_previous_close_on_gaps() -> None:
    # 第二根跳空高开：区间只有 1，但相对前收 9 的真实波幅是 11。
    assert wilder_atr(_bars([(10, 8, 9), (20, 19, 19.5)]), 1) == pytest.approx(11.0)
    assert wilder_atr(_bars([(20, 19, 19.5), (10, 8, 9)]), 1) == pytest.approx(11.5)


@pytest.mark.parametrize(("count", "has_value"), [(0, False), (14, False), (15, True), (40, True)])
def test_wilder_atr_needs_period_plus_one_bars(count: int, has_value: bool) -> None:
    bars = _bars([(101.0 + i, 99.0 + i, 100.0 + i) for i in range(count)])
    assert (wilder_atr(bars, 14) is not None) is has_value


@pytest.mark.parametrize("period", [0, -1])
def test_wilder_atr_rejects_non_positive_period(period: int) -> None:
    with pytest.raises(ValueError, match="period"):
        wilder_atr(_bars(HAND_ROWS), period)


@pytest.mark.parametrize("width", [0.0, 3.0, 250.0])
def test_wilder_atr_of_constant_range_equals_the_range(width: float) -> None:
    bars = _bars([(100 + width / 2, 100 - width / 2, 100.0)] * 30)
    assert wilder_atr(bars, 14) == pytest.approx(width)


@pytest.mark.parametrize("scale", [0.5, 3.0, 1000.0])
def test_wilder_atr_scales_linearly_and_is_shift_invariant(scale: float) -> None:
    rows = [(10 + (i * 7) % 5, 6 - (i * 3) % 4, 8 + (i * 5) % 3) for i in range(40)]
    base = wilder_atr(_bars([(float(h), float(lo), float(c)) for h, lo, c in rows]), 14)
    scaled = wilder_atr(_bars([(h * scale, lo * scale, c * scale) for h, lo, c in rows]), 14)
    shifted = wilder_atr(_bars([(h + 500.0, lo + 500.0, c + 500.0) for h, lo, c in rows]), 14)
    assert base is not None
    assert base > 0
    assert scaled == pytest.approx(base * scale)
    assert shifted == pytest.approx(base)


def test_wilder_atr_stays_within_true_range_bounds() -> None:
    rows = [(10.0 + (i * 7) % 5, 6.0 - (i * 3) % 4, 8.0 + (i * 5) % 3) for i in range(60)]
    atr = wilder_atr(_bars(rows), 14)
    ranges = [h - lo for h, lo, _ in rows]
    assert atr is not None
    assert min(ranges) <= atr <= max(ranges) + 5


def _options(*rows: tuple[str, float, float, float | None]) -> OptionsBlock:
    total = sum(oi for _, _, oi, _ in rows) or 1.0
    expiries = tuple(
        ExpiryRow(
            expiry=expiry,
            rem_h=rem_h,
            oi_btc=oi,
            oi_share=oi / total,
            max_pain=mp,
            call_wall=None,
            put_wall=None,
            expected_move_up=None,
            expected_move_dn=None,
            atm_iv=None,
        )
        for expiry, rem_h, oi, mp in rows
    )
    return build_options_block().model_copy(update={"expiries": expiries})


def test_maxpain_pull_matches_hand_calculation(rules: MarketRules) -> None:
    options = _options(("2026-12-21", 42.0, 400.0, 102_000.0), ("2027-03-26", 2000.0, 600.0, 9e4))
    pull = maxpain_pull(100_000.0, 1_000.0, options, rules.kpi)
    assert pull is not None
    assert pull.dist_atr == pytest.approx(2.0)
    assert pull.decay_w == pytest.approx(0.75)
    assert pull.oi_share == pytest.approx(0.4)
    assert pull.pull == pytest.approx(0.6)
    assert (pull.mp_px, pull.rem_h, pull.expiry) == (102_000.0, 42.0, "2026-12-21")


def test_maxpain_pull_is_negative_when_pain_is_below_price(rules: MarketRules) -> None:
    pull = maxpain_pull(100_000.0, 500.0, _options(("2026-12-21", 84.0, 10.0, 99_000.0)), rules.kpi)
    assert pull is not None
    assert pull.dist_atr == pytest.approx(-2.0)
    assert pull.pull == pytest.approx(-2.0 * 0.5 * 1.0)


@pytest.mark.parametrize(
    ("rem_h", "decay"), [(0.0, 1.0), (84.0, 0.5), (168.0, 0.0), (168.01, None), (500.0, None)]
)
def test_maxpain_pull_window_boundary(
    rules: MarketRules, rem_h: float, decay: float | None
) -> None:
    pull = maxpain_pull(
        100_000.0, 1_000.0, _options(("2026-12-25", rem_h, 5.0, 101_000.0)), rules.kpi
    )
    if decay is None:
        assert pull is None
    else:
        assert pull is not None
        assert pull.decay_w == pytest.approx(decay)


def test_maxpain_pull_picks_largest_oi_among_eligible_expiries(rules: MarketRules) -> None:
    options = _options(
        ("2026-12-20", 10.0, 50.0, 99_000.0),
        ("2026-12-22", 60.0, 300.0, None),  # 没有痛点价：跳过
        ("2026-12-25", 130.0, 200.0, 105_000.0),
        ("2027-01-29", 900.0, 900.0, 110_000.0),  # 超出窗口
    )
    pull = maxpain_pull(100_000.0, 1_000.0, options, rules.kpi)
    assert pull is not None
    assert pull.expiry == "2026-12-25"


def test_maxpain_pull_tie_prefers_the_nearest_expiry(rules: MarketRules) -> None:
    options = _options(("2026-12-20", 10.0, 50.0, 99_000.0), ("2026-12-25", 130.0, 50.0, 105_000.0))
    pull = maxpain_pull(100_000.0, 1_000.0, options, rules.kpi)
    assert pull is not None
    assert pull.expiry == "2026-12-20"


@pytest.mark.parametrize(
    ("price", "atr"), [(None, 1_000.0), (100_000.0, None), (100_000.0, 0.0), (100_000.0, -1.0)]
)
def test_maxpain_pull_needs_price_and_positive_atr(
    rules: MarketRules, price: float | None, atr: float | None
) -> None:
    options = _options(("2026-12-21", 42.0, 400.0, 102_000.0))
    assert maxpain_pull(price, atr, options, rules.kpi) is None


def test_maxpain_pull_without_options_or_expiries(rules: MarketRules) -> None:
    assert maxpain_pull(100_000.0, 1_000.0, None, rules.kpi) is None
    assert maxpain_pull(100_000.0, 1_000.0, _options(), rules.kpi) is None


def test_maxpain_pull_is_none_when_window_exceeds_contract_range(rules: MarketRules) -> None:
    wide = rules.kpi.model_copy(update={"maxpain_window_h": 400.0})
    options = _options(("2026-12-30", 300.0, 400.0, 102_000.0))
    assert maxpain_pull(100_000.0, 1_000.0, options, wide) is None


def _inputs(**overrides: object) -> MarketInputs:
    hourly = [(100_100.0 + i, 99_900.0 + i, 100_000.0 + i) for i in range(20)]
    daily = [(101_000.0, 99_000.0, 90_000.0 + 100 * i) for i in range(55)]
    base: dict[str, object] = {
        "symbol": "BTC",
        "price": 100_000.0,
        "price_24h_ago": 96_000.0,
        "bars_1h": _bars(hourly, "1h"),
        "bars_4h": _bars(hourly, "4h"),
        "bars_1d": _bars(daily, "1d"),
        "spot_binance": 99_980.0,
        "spot_coinbase": 100_030.0,
        "options": build_options_block(),
        "health": (
            SourceHealth("binance.rest", True, 1_800_000_000_000, 42, None),
            SourceHealth("coinbase.ws", False, None, None, "连接被重置"),
        ),
    }
    return MarketInputs(**{**base, **overrides})  # type: ignore[arg-type]


def test_build_market_block_full(rules: MarketRules) -> None:
    inputs = _inputs()
    block = build_market_block(inputs, rules)
    assert block.symbol == "BTC"
    assert block.price == 100_000.0
    assert block.change_24h_pct == pytest.approx((100_000 / 96_000 - 1) * 100)
    assert block.atr_1h == pytest.approx(wilder_atr(inputs.bars_1h, 14))
    assert block.atr_4h == pytest.approx(wilder_atr(inputs.bars_4h, 14))
    ma = sum(90_000.0 + 100 * i for i in range(55)) / 55
    assert block.ma55_daily == pytest.approx(ma)
    assert block.ma55_dist_pct == pytest.approx((100_000 / ma - 1) * 100)
    assert block.ma55_bias == "long_only"
    assert block.cb_premium_usd == pytest.approx(50.0)
    assert block.cb_premium_pct == pytest.approx(50.0 / 99_980.0 * 100)
    sample = build_options_block()
    kpi = block.options_kpi
    assert (kpi.dvol, kpi.skew_25d_7d, kpi.pc_ratio_oi, kpi.gex_m, kpi.gamma_flip) == (
        sample.dvol, sample.skew_25d_7d, sample.pc_ratio_oi, sample.gex_total_m, sample.gamma_flip,
    )  # fmt: skip
    assert block.maxpain_pull == maxpain_pull(100_000.0, block.atr_4h, sample, rules.kpi)
    assert block.data_health == (
        DataHealth(source="binance.rest", ok=True, last_ok_ms=1_800_000_000_000, latency_ms=42,
                   error=None),
        DataHealth(source="coinbase.ws", ok=False, last_ok_ms=None, latency_ms=None,
                   error="连接被重置"),
    )  # fmt: skip


def test_build_market_block_uses_only_the_latest_ma_period_bars(rules: MarketRules) -> None:
    daily = [(1.0, 1.0, 1.0)] * 10 + [(101_000.0, 99_000.0, 100_000.0)] * 55
    block = build_market_block(_inputs(bars_1d=_bars(daily, "1d")), rules)
    assert block.ma55_daily == pytest.approx(100_000.0)
    assert block.ma55_dist_pct == pytest.approx(0.0)
    assert block.ma55_bias == "long_only"  # 等于均线记为 long_only


def test_build_market_block_below_ma_is_short_only(rules: MarketRules) -> None:
    block = build_market_block(_inputs(price=80_000.0), rules)
    assert block.ma55_bias == "short_only"
    assert block.ma55_dist_pct is not None
    assert block.ma55_dist_pct < 0


def test_build_market_block_with_insufficient_history(rules: MarketRules) -> None:
    inputs = _inputs(
        bars_1h=_bars([(2.0, 1.0, 1.5)] * 14),
        bars_4h=[],
        bars_1d=_bars([(2.0, 1.0, 1.5)] * 54, "1d"),
        price_24h_ago=None,
    )
    block = build_market_block(inputs, rules)
    assert block.atr_1h is None
    assert block.atr_4h is None
    assert (block.ma55_daily, block.ma55_dist_pct, block.ma55_bias) == (None, None, None)
    assert block.change_24h_pct is None
    assert block.maxpain_pull is None  # 没有 atr_4h


def test_build_market_block_without_price_or_spot_or_options(rules: MarketRules) -> None:
    block = build_market_block(
        _inputs(price=None, spot_coinbase=None, options=None, health=()), rules
    )
    assert block.price is None
    assert block.change_24h_pct is None
    assert block.ma55_daily is not None
    assert (block.ma55_dist_pct, block.ma55_bias) == (None, None)
    assert (block.cb_premium_usd, block.cb_premium_pct) == (None, None)
    kpi = block.options_kpi
    assert (kpi.dvol, kpi.skew_25d_7d, kpi.pc_ratio_oi, kpi.gex_m, kpi.gamma_flip) == (None,) * 5
    assert block.maxpain_pull is None
    assert block.data_health == ()


@pytest.mark.parametrize(
    "overrides", [{"spot_binance": None}, {"spot_binance": 0.0}, {"price_24h_ago": 0.0}]
)
def test_build_market_block_guards_zero_denominators(
    rules: MarketRules, overrides: dict[str, object]
) -> None:
    block = build_market_block(_inputs(**overrides), rules)
    if "spot_binance" in overrides:
        assert (block.cb_premium_usd, block.cb_premium_pct) == (None, None)
    else:
        assert block.change_24h_pct is None
