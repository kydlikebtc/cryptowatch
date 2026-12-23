"""`P_funding_*`：按 OI 加权、缺所重新归一、缺 OI 改等权、两端同一组场所。"""

from __future__ import annotations

import pytest

from quant.factors.spec import RawResult
from quant.rules import RulesError
from quant.series import HOUR_MS, MINUTE_MS, Point

from .fakes import FakeReader
from .pose_world import OFFICIAL as T
from .pose_world import run, snap

VENUES = ("binance", "bybit", "okx", "hyperliquid")
DAY_AGO = T - 24 * HOUR_MS
Table = dict[str, float]


def _points(prefix: str, table: Table, at_ms: int = T) -> dict[str, tuple[Point, ...]]:
    return {f"{prefix}:{venue}": (snap(at_ms, value),) for venue, value in table.items()}


def _merge(*parts: dict[str, tuple[Point, ...]]) -> FakeReader:
    keys = {key for part in parts for key in part}
    return FakeReader(
        point_series={k: tuple(p for part in parts for p in part.get(k, ())) for k in keys}
    )


def _reader(rates: Table, oi: Table) -> FakeReader:
    return _merge(_points("funding_8h_pct", rates), _points("oi_base", oi))


RATES = {"binance": 0.01, "bybit": 0.02, "okx": 0.03, "hyperliquid": 0.04}
OI = {"binance": 100.0, "bybit": 50.0, "okx": 30.0, "hyperliquid": 20.0}


def test_rates_are_weighted_by_open_interest() -> None:
    # (0.01×100 + 0.02×50 + 0.03×30 + 0.04×20) ÷ 200
    result = run("P_funding_8h", _reader(RATES, OI), T)
    assert result.raw == pytest.approx(0.0185)
    assert (result.coverage, result.as_of_ms) == (1.0, T)


def test_absent_venues_are_renormalized_away() -> None:
    rates = {"binance": 0.01, "bybit": 0.02}
    result = run("P_funding_8h", _reader(rates, OI), T)
    assert result.raw == pytest.approx((0.01 * 100 + 0.02 * 50) / 150)
    assert result.coverage == 0.5
    low = run("P_funding_8h", _reader(rates, OI), T, min_coverage=0.6)
    assert (low.raw, low.reason, low.coverage) == (None, "low_coverage", 0.5)


@pytest.mark.parametrize("oi", [{"bybit": 50.0}, {**OI, "okx": 0.0}, {}])
def test_missing_or_zero_oi_falls_back_to_equal_weights(oi: Table) -> None:
    assert run("P_funding_8h", _reader(RATES, oi), T).raw == pytest.approx(0.025)


def test_oi_of_an_absent_venue_does_not_matter() -> None:
    rates = {"binance": 0.01, "bybit": 0.02}
    oi = {"binance": 100.0, "bybit": 50.0}
    assert run("P_funding_8h", _reader(rates, oi), T).raw == pytest.approx(2 / 150)


def test_side_factor_is_configurable_and_must_cover_every_venue() -> None:
    reader = _reader({"binance": 0.01, "bybit": 0.03}, OI)
    halved = {"binance": 1.0, "bybit": 0.5, "okx": 1.0, "hyperliquid": 1.0}
    result = run("P_funding_8h", reader, T, oi_side_factor=halved)
    assert result.raw == pytest.approx((0.01 * 100 + 0.03 * 25) / 125)
    with pytest.raises(RulesError, match="bybit"):
        run("P_funding_8h", reader, T, oi_side_factor={"binance": 1.0})


def test_rates_and_oi_have_their_own_freshness() -> None:
    rates = _points("funding_8h_pct", RATES, T - 7 * HOUR_MS)
    fresh_oi = _points("oi_base", OI, T - 59 * MINUTE_MS)
    result = run("P_funding_8h", _merge(rates, fresh_oi), T)
    assert result.raw == pytest.approx(0.0185)
    assert result.as_of_ms == T - 59 * MINUTE_MS
    old_oi = _points("oi_base", OI, T - 60 * MINUTE_MS)
    equal = run("P_funding_8h", _merge(rates, old_oi), T)
    assert equal.raw == pytest.approx(0.025)
    assert equal.as_of_ms == T - 7 * HOUR_MS  # 没用上的 OI 不算数
    expired = _merge(_points("funding_8h_pct", RATES, T - 8 * HOUR_MS), _points("oi_base", OI))
    assert run("P_funding_8h", expired, T) == RawResult.missing("stale_input", coverage=0.0)


# ------------------------------------------------------------------ 24 小时变化
def test_change_compares_the_same_venues_at_both_ends() -> None:
    now = _points("funding_8h_pct", RATES)
    past = _points("funding_8h_pct", {"binance": 0.03, "bybit": 0.03}, DAY_AGO)
    ois = [_points("oi_base", OI), _points("oi_base", {**OI, "bybit": 100.0}, DAY_AGO)]
    result = run("P_funding_chg_24h", _merge(past, now, *ois), T)
    # 只比两端都在场的币安与 Bybit；两端各用当时的 OI 权重。
    assert result.raw == pytest.approx((0.01 * 100 + 0.02 * 50) / 150 - 0.03)
    assert (result.coverage, result.as_of_ms) == (0.5, T)


def test_change_uses_one_weighting_at_both_ends() -> None:
    rates_now = _points("funding_8h_pct", {"binance": 0.01, "bybit": 0.03})
    rates_past = _points("funding_8h_pct", {"binance": 0.02, "bybit": 0.06}, DAY_AGO)
    only_now = _merge(rates_past, rates_now, _points("oi_base", OI))
    # 一天前没有 OI：两端都改等权，而不是一端加权一端等权。
    assert run("P_funding_chg_24h", only_now, T).raw == pytest.approx(0.02 - 0.04)


def test_change_without_a_common_venue_is_low_coverage() -> None:
    now = _points("funding_8h_pct", {"binance": 0.01})
    past = _points("funding_8h_pct", {"bybit": 0.03}, DAY_AGO)
    result = run("P_funding_chg_24h", _merge(past, now), T)
    assert (result.raw, result.reason, result.coverage) == (None, "low_coverage", 0.0)
    assert run("P_funding_chg_24h", _merge(past), T).reason == "stale_input"
    assert run("P_funding_chg_24h", _merge(now), T).reason == "low_coverage"


# ------------------------------------------------------------------ 跨所极差
def test_dispersion_is_the_range_across_venues() -> None:
    result = run("P_funding_disp", _reader(RATES, {}), T)
    assert result.raw == pytest.approx(0.03)
    assert result.coverage == 1.0
    pair = run("P_funding_disp", _reader({"binance": 0.02, "okx": -0.01}, {}), T)
    assert pair.raw == pytest.approx(0.03)
    assert pair.coverage == 0.5
    same = run("P_funding_disp", _reader({"binance": 0.02, "okx": 0.02}, {}), T)
    assert same.raw == 0.0  # 两所费率相同是真实读数


def test_dispersion_needs_enough_venues() -> None:
    one = run("P_funding_disp", _reader({"binance": 0.02}, {}), T)
    assert (one.raw, one.reason, one.coverage) == (None, "low_coverage", 0.25)
    assert run("P_funding_disp", FakeReader(), T).reason == "no_data"


def test_empty_venue_list_or_zero_age_is_a_rules_error() -> None:
    for changes in ({"venues": ()}, {"max_age_h": 0}):
        with pytest.raises(RulesError):
            run("P_funding_disp", _reader(RATES, {}), T, **changes)
