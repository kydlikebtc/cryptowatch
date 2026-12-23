"""资金费率：8h 折算、d1/d4/d24、取点容差、状态表每个阈值边界、缺数据为 null。"""

from __future__ import annotations

import pytest

from contract import FUNDING_VENUES, FundingRow, FundingVenue
from market.calc.funding import funding_rows
from market.calc.types import FundingInputs
from market.domain import FundingSnap, OiSnap, PriceSnap, Venue
from market.rules import MarketRules
from market.rules.funding_states import expand_states

NOW = 1_800_000_000_000
HOUR_MS = 3_600_000
MIN_MS = 60_000
TOL_MS = 10 * MIN_MS  # 默认规则 lookback_tolerance_min = 10


def _f(
    hours_ago: float, rate_pct: float, interval_h: float = 8.0, venue: Venue = "binance"
) -> FundingSnap:
    return FundingSnap(venue, "BTC", NOW - int(hours_ago * HOUR_MS), rate_pct, interval_h)


def _oi(hours_ago: float, base: float) -> OiSnap:
    return OiSnap("binance", "BTC", NOW - int(hours_ago * HOUR_MS), base, base * 100_000)


def _px(hours_ago: float, last: float | None, mark: float | None = None) -> PriceSnap:
    return PriceSnap("binance", "BTC", NOW - int(hours_ago * HOUR_MS), mark, None, last, None)


def _inputs(
    venue: FundingVenue = "binance",
    funding: list[FundingSnap] | None = None,
    oi: list[OiSnap] | None = None,
    prices: list[PriceSnap] | None = None,
) -> FundingInputs:
    return FundingInputs(venue, funding or [], oi or [], prices or [])


def _row(rows: tuple[FundingRow, ...], venue: str = "binance") -> FundingRow:
    return next(r for r in rows if r.venue == venue)


def _scenario(rate_pct: float, oi_now: float, px_now: float) -> FundingInputs:
    """当前费率 `rate_pct`（8h 合约），4h 前 OI = 1000、价格 = 100000。"""
    return _inputs(
        funding=[_f(0, rate_pct)],
        oi=[_oi(4, 1000.0), _oi(0, oi_now)],
        prices=[_px(4, 100_000.0), _px(0, px_now)],
    )


def _null_row(venue: FundingVenue) -> FundingRow:
    return FundingRow(
        venue=venue, rate_8h_pct=None, interval_h=None, d1=None, d4=None, d24=None,
        oi_d4_pct=None, px_d4_pct=None, state_code=None, state_label=None, tone=None,
    )  # fmt: skip


def test_rows_are_fixed_order_and_null_without_inputs(rules: MarketRules) -> None:
    rows = funding_rows([], NOW, rules.funding)
    assert tuple(r.venue for r in rows) == FUNDING_VENUES
    assert rows == tuple(_null_row(v) for v in ("binance", "bybit", "okx", "hyperliquid"))
    empty = funding_rows([_inputs("okx"), _inputs("binance")], NOW, rules.funding)
    assert empty == rows


@pytest.mark.parametrize(
    ("rate_pct", "interval_h", "expected"),
    [(0.01, 8.0, 0.01), (0.01, 4.0, 0.02), (0.00125, 1.0, 0.01), (-0.003, 1.0, -0.024)],
)
def test_rate_is_normalised_to_eight_hours(
    rules: MarketRules, rate_pct: float, interval_h: float, expected: float
) -> None:
    rows = funding_rows([_inputs("hyperliquid", [_f(0, rate_pct, interval_h)])], NOW, rules.funding)
    row = _row(rows, "hyperliquid")
    assert row.rate_8h_pct == pytest.approx(expected)
    assert row.interval_h == interval_h


def test_deltas_match_hand_calculation(rules: MarketRules) -> None:
    funding = [_f(24, 0.004), _f(12, 0.5), _f(4, 0.006, 4.0), _f(1, 0.011), _f(0, 0.01)]
    row = _row(funding_rows([_inputs(funding=funding)], NOW, rules.funding))
    assert row.rate_8h_pct == pytest.approx(0.01)
    assert row.d1 == pytest.approx(0.01 - 0.011)
    assert row.d4 == pytest.approx(0.01 - 0.012)  # 4h 前是 4h 合约，先折成 8h 再比
    assert row.d24 == pytest.approx(0.01 - 0.004)


def test_delta_uses_the_snapshot_nearest_to_the_target(rules: MarketRules) -> None:
    funding = [_f(1.1, 0.02), _f(1.02, 0.03), _f(0.9, 0.04), _f(0, 0.01)]
    row = _row(funding_rows([_inputs(funding=funding)], NOW, rules.funding))
    assert row.d1 == pytest.approx(0.01 - 0.03)


@pytest.mark.parametrize(
    ("offset_ms", "has_value"),
    [(0, True), (TOL_MS, True), (-TOL_MS, True), (TOL_MS + 1, False), (-TOL_MS - 1, False)],
)
def test_lookback_tolerance_boundary(rules: MarketRules, offset_ms: int, has_value: bool) -> None:
    past = FundingSnap("binance", "BTC", NOW - 4 * HOUR_MS + offset_ms, 0.02, 8.0)
    row = _row(funding_rows([_inputs(funding=[past, _f(0, 0.01)])], NOW, rules.funding))
    assert (row.d4 is not None) is has_value
    assert row.d1 is None
    assert row.d24 is None


@pytest.mark.parametrize(("age_ms", "is_fresh"), [(TOL_MS, True), (TOL_MS + 1, False)])
def test_stale_latest_snapshot_is_not_passed_off_as_current(
    rules: MarketRules, age_ms: int, is_fresh: bool
) -> None:
    latest = FundingSnap("binance", "BTC", NOW - age_ms, 0.01, 8.0)
    row = _row(funding_rows([_inputs(funding=[latest])], NOW, rules.funding))
    assert (row.rate_8h_pct is not None) is is_fresh
    assert (row.interval_h is not None) is is_fresh


def test_oi_and_price_change_over_four_hours(rules: MarketRules) -> None:
    inputs = _inputs(
        funding=[_f(0, 0.01)],
        oi=[_oi(4, 1000.0), _oi(2, 5.0), _oi(0, 1025.0)],
        prices=[_px(4, None, mark=98_000.0), _px(0, 100_000.0, mark=1.0)],
    )
    row = _row(funding_rows([inputs], NOW, rules.funding))
    assert row.oi_d4_pct == pytest.approx(2.5)
    # 4h 前没有 last_price，退回 mark_price；当前有 last_price 就用它。
    assert row.px_d4_pct == pytest.approx((100_000 / 98_000 - 1) * 100)
    assert row.state_code == "neutral_oi_up_px_up"


def test_price_snapshots_without_any_price_are_ignored(rules: MarketRules) -> None:
    inputs = _inputs(
        funding=[_f(0, 0.01)],
        oi=[_oi(4, 1000.0), _oi(0, 1025.0)],
        prices=[_px(4, 98_000.0), _px(0, None)],
    )
    row = _row(funding_rows([inputs], NOW, rules.funding))
    assert row.px_d4_pct is None
    assert (row.state_code, row.state_label, row.tone) == (None, None, None)


@pytest.mark.parametrize(
    ("rate_pct", "level"),
    [
        (-0.03, "negative"), (-0.000001, "negative"), (0.0, "neutral"), (0.019999, "neutral"),
        (0.02, "elevated"), (0.049999, "elevated"), (0.05, "extreme"), (0.3, "extreme"),
    ],
)  # fmt: skip
def test_rate_level_thresholds(rules: MarketRules, rate_pct: float, level: str) -> None:
    row = _row(funding_rows([_scenario(rate_pct, 1000.0, 100_000.0)], NOW, rules.funding))
    assert row.state_code == f"{level}_oi_flat_px_flat"


@pytest.mark.parametrize(
    ("oi_now", "oi_dir"),
    [(1003.5, "up"), (1002.5, "flat"), (1000.0, "flat"), (997.5, "flat"), (996.5, "down")],
)
@pytest.mark.parametrize(
    ("px_now", "px_dir"),
    [(100_250.0, "up"), (100_150.0, "flat"), (99_850.0, "flat"), (99_750.0, "down")],
)
def test_direction_dead_zones(
    rules: MarketRules, oi_now: float, oi_dir: str, px_now: float, px_dir: str
) -> None:
    row = _row(funding_rows([_scenario(0.01, oi_now, px_now)], NOW, rules.funding))
    assert row.state_code == f"neutral_oi_{oi_dir}_px_{px_dir}"


OI_NOW = {"up": 1010.0, "down": 990.0, "flat": 1000.0}
PX_NOW = {"up": 101_000.0, "down": 99_000.0, "flat": 100_000.0}
RATE = {"extreme": 0.08, "elevated": 0.03, "neutral": 0.005, "negative": -0.02}


@pytest.mark.parametrize("level", list(RATE))
@pytest.mark.parametrize("oi_dir", list(OI_NOW))
@pytest.mark.parametrize("px_dir", list(PX_NOW))
def test_every_combination_maps_to_exactly_one_table_state(
    rules: MarketRules, level: str, oi_dir: str, px_dir: str
) -> None:
    inputs = _scenario(RATE[level], OI_NOW[oi_dir], PX_NOW[px_dir])
    row = _row(funding_rows([inputs], NOW, rules.funding))
    matches = [
        s for s in expand_states(rules.funding)
        if (s.level, s.oi, s.px) == (level, oi_dir, px_dir)
    ]  # fmt: skip
    assert len(matches) == 1
    assert (row.state_code, row.state_label, row.tone) == (
        matches[0].code, matches[0].label, matches[0].tone,
    )  # fmt: skip


def test_level_tone_overrides_motion_tone(rules: MarketRules) -> None:
    hot = _row(funding_rows([_scenario(0.08, 1010.0, 101_000.0)], NOW, rules.funding))
    calm = _row(funding_rows([_scenario(0.005, 1010.0, 101_000.0)], NOW, rules.funding))
    assert (hot.state_label, hot.tone) == ("极高·增仓上行", "caution")
    assert (calm.state_label, calm.tone) == ("中性·增仓上行", "bullish")


@pytest.mark.parametrize("missing", ["oi", "prices", "oi_past", "px_past"])
def test_state_is_null_when_any_input_is_missing(rules: MarketRules, missing: str) -> None:
    oi = [_oi(4, 1000.0), _oi(0, 1010.0)]
    prices = [_px(4, 100_000.0), _px(0, 101_000.0)]
    variants = {
        "oi": _inputs(funding=[_f(0, 0.01)], prices=prices),
        "prices": _inputs(funding=[_f(0, 0.01)], oi=oi),
        "oi_past": _inputs(funding=[_f(0, 0.01)], oi=oi[1:], prices=prices),
        "px_past": _inputs(funding=[_f(0, 0.01)], oi=oi, prices=prices[1:]),
    }
    row = _row(funding_rows([variants[missing]], NOW, rules.funding))
    assert row.rate_8h_pct == pytest.approx(0.01)
    assert (row.state_code, row.state_label, row.tone) == (None, None, None)


def test_state_is_null_without_funding_even_if_oi_and_price_exist(rules: MarketRules) -> None:
    inputs = _inputs(
        oi=[_oi(4, 1000.0), _oi(0, 1010.0)], prices=[_px(4, 100_000.0), _px(0, 101_000.0)]
    )
    row = _row(funding_rows([inputs], NOW, rules.funding))
    assert row.rate_8h_pct is None
    assert row.oi_d4_pct == pytest.approx(1.0)
    assert row.px_d4_pct == pytest.approx(1.0)
    assert row.state_code is None


def test_zero_past_values_do_not_divide(rules: MarketRules) -> None:
    inputs = _inputs(
        funding=[_f(0, 0.01)],
        oi=[_oi(4, 0.0), _oi(0, 1010.0)],
        prices=[_px(4, 100_000.0), _px(0, 101_000.0)],
    )
    row = _row(funding_rows([inputs], NOW, rules.funding))
    assert row.oi_d4_pct is None
    assert row.state_code is None


def test_venues_are_independent(rules: MarketRules) -> None:
    rows = funding_rows(
        [
            _inputs("hyperliquid", [_f(0, 0.01, 1.0, "hyperliquid")]),
            _scenario(0.03, 1010.0, 99_000.0),
        ],
        NOW,
        rules.funding,
    )
    assert _row(rows).state_code == "elevated_oi_up_px_down"
    assert _row(rows, "hyperliquid").rate_8h_pct == pytest.approx(0.08)
    assert _row(rows, "bybit") == _null_row("bybit")


def test_duplicate_venue_is_rejected(rules: MarketRules) -> None:
    with pytest.raises(ValueError, match="binance"):
        funding_rows([_inputs(), _inputs()], NOW, rules.funding)


def test_inputs_are_not_mutated(rules: MarketRules) -> None:
    funding = [_f(4, 0.02), _f(0, 0.01)]
    snapshot = list(funding)
    funding_rows([_inputs(funding=funding)], NOW, rules.funding)
    assert funding == snapshot
