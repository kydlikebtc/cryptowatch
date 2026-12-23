"""外部族 `E_` 的手算夹具与缺数据用例。"""

from __future__ import annotations

import math

import pytest

from quant.factors.spec import RawResult
from quant.series import DAY_MS, HOUR_MS, TF_MS, Point

from .fakes import BarKey, FakeReader, make_bar
from .pose_world import OFFICIAL as T
from .pose_world import daily, run, snap

TODAY = T // DAY_MS * DAY_MS
YESTERDAY = TODAY - DAY_MS
PX: BarKey = ("binance", "perp", "15m")
WEEK_AGO = T - 168 * HOUR_MS


def _one(metric: str, *points: Point) -> FakeReader:
    return FakeReader(point_series={metric: points})


# ------------------------------------------------------------------ 稳定币
def _caps(*pairs: tuple[int, float]) -> FakeReader:
    points = (daily(YESTERDAY - ago * DAY_MS, v, 6) for ago, v in sorted(pairs, reverse=True))
    return _one("stable_cap_usd", *points)


def test_stablecoin_change_pairs_days_exactly_seven_apart() -> None:
    result = run("E_stable_chg_7d", _caps((8, 1.0), (7, 2.0e11), (6, 5.0), (0, 2.02e11)), T)
    assert result.raw == pytest.approx(1.0)
    assert result.as_of_ms == TODAY + 6 * HOUR_MS
    gap = run("E_stable_chg_7d", _caps((8, 2e11), (6, 2e11), (0, 2.02e11)), T)
    assert (gap.raw, gap.reason) == (None, "low_coverage")


def test_stablecoin_staleness_and_zero_base() -> None:
    reader = _caps((9, 2e11), (2, 2e11))  # 最新值的可得时刻是两天零六小时前
    assert run("E_stable_chg_7d", reader, T).reason == "stale_input"
    assert run("E_stable_chg_7d", _caps((7, 0.0), (0, 2e11)), T).reason == "zero_dispersion"


# ------------------------------------------------------------------ BTC 相对纳指
def _btc(now: float = 66_000.0, past: float = 60_000.0) -> dict[BarKey, tuple[object, ...]]:
    m15 = TF_MS["15m"]
    return {PX: (make_bar(WEEK_AGO - m15, past, tf="15m"), make_bar(T - m15, now, tf="15m"))}


def _qqq(**venues: tuple[Point, ...]) -> FakeReader:
    series = {f"qqq_px:{venue}": points for venue, points in venues.items()}
    return FakeReader(bar_series=_btc(), point_series=series)  # type: ignore[arg-type]


FULL = (snap(WEEK_AGO, 500.0), snap(T, 525.0))
BTC_LOG = math.log(66_000 / 60_000)


def test_btc_minus_qqq_is_a_log_return_gap_in_points() -> None:
    result = run("E_btc_qqq", _qqq(binance=FULL), T)
    assert result.raw == pytest.approx((BTC_LOG - math.log(1.05)) * 100)
    assert (result.coverage, result.as_of_ms) == (1.0, T)


def test_qqq_backup_venue_is_used_only_as_a_whole() -> None:
    backup = (snap(WEEK_AGO, 400.0), snap(T, 440.0))
    # 币安只有最新一端：整条换成 Bybit，绝不把两所的价格拼成一个收益。
    result = run("E_btc_qqq", _qqq(binance=FULL[1:], bybit=backup), T)
    assert result.raw == pytest.approx((BTC_LOG - math.log(1.1)) * 100)
    both = run("E_btc_qqq", _qqq(binance=FULL, bybit=backup), T)
    assert both.raw == pytest.approx((BTC_LOG - math.log(1.05)) * 100)
    split = run("E_btc_qqq", _qqq(binance=FULL[1:], bybit=backup[:1]), T)
    assert (split.raw, split.reason) == (None, "low_coverage")


def test_qqq_age_limit_applies_to_both_ends() -> None:
    aged = (snap(WEEK_AGO - HOUR_MS, 500.0), snap(T - HOUR_MS, 525.0))
    assert run("E_btc_qqq", _qqq(binance=aged), T).reason is None
    old = (snap(WEEK_AGO, 500.0), snap(T - 2 * HOUR_MS, 525.0))
    assert run("E_btc_qqq", _qqq(binance=old), T).reason == "stale_input"
    assert run("E_btc_qqq", _qqq(), T).reason == "no_data"


def test_btc_needs_both_ends_and_positive_prices() -> None:
    series = {"qqq_px:binance": FULL}
    last_only = FakeReader(
        bar_series={PX: (make_bar(T - TF_MS["15m"], 1.0, tf="15m"),)}, point_series=series
    )
    assert run("E_btc_qqq", last_only, T).reason == "low_coverage"
    assert run("E_btc_qqq", FakeReader(point_series=series), T).reason == "no_data"
    bad = FakeReader(bar_series=_btc(past=0.0), point_series=series)  # type: ignore[arg-type]
    assert run("E_btc_qqq", bad, T).reason == "low_coverage"  # 价格为 0 是坏数据，当缺失
    zero = _qqq(binance=(snap(WEEK_AGO, 0.0), snap(T, 525.0)))
    assert run("E_btc_qqq", zero, T).reason == "low_coverage"


# ------------------------------------------------------------------ 链上
def _chain(metric: str, days: int, last: float = -6e8) -> FakeReader:
    """最近 `days` 个完整日：当日为 `last`，其余绝对值都是 2e8、正负交替。"""
    past = (daily(YESTERDAY - k * DAY_MS, 2e8 if k % 2 else -2e8) for k in range(days - 1, 0, -1))
    return _one(metric, *past, daily(YESTERDAY, last))


def test_onchain_profit_is_scaled_by_the_median_magnitude() -> None:
    result = run("E_onchain_nrpl", _chain("onchain.nrpl_usd", 120), T)
    assert result.raw == pytest.approx(-3.0)
    assert (result.coverage, result.as_of_ms) == (1.0, TODAY + 3 * HOUR_MS)
    half = run("E_onchain_nrpl", _chain("onchain.nrpl_usd", 45), T)
    assert half.raw == pytest.approx(-3.0)
    assert half.coverage == 0.5
    short = run("E_onchain_nrpl", _chain("onchain.nrpl_usd", 44), T)
    assert (short.raw, short.reason) == (None, "short_baseline")


def test_onchain_profit_with_a_flat_or_stale_baseline() -> None:
    zeros = _one(
        "onchain.nrpl_usd", *(daily(YESTERDAY - k * DAY_MS, 0.0) for k in range(89, -1, -1))
    )
    assert run("E_onchain_nrpl", zeros, T).reason == "zero_dispersion"
    late = T + DAY_MS + 12 * HOUR_MS  # 最新值的可得时刻已是 45 小时前
    for factor_id, metric in (
        ("E_onchain_nrpl", "onchain.nrpl_usd"), ("E_onchain_cdd", "onchain.cdd"),
    ):  # fmt: skip
        assert run(factor_id, _chain(metric, 90), late).reason == "stale_input"


def test_onchain_level_is_the_last_published_day() -> None:
    reader = _one("onchain.cdd", daily(YESTERDAY - DAY_MS, 5e6), daily(YESTERDAY, 7e6))
    assert run("E_onchain_cdd", reader, T) == RawResult.ok(
        7e6, coverage=1.0, as_of_ms=TODAY + 3 * HOUR_MS
    )


# ------------------------------------------------------------------ 宏观事件窗口
def _calendar(*pairs: tuple[int, float]) -> FakeReader:
    """（距 t 多少小时之前写入, 事件在 t 之后多少小时）。"""
    points = (
        snap(T - ago * HOUR_MS, T + ahead * HOUR_MS) for ago, ahead in sorted(pairs, reverse=True)
    )
    return _one("cal.next_high_ms", *points)


@pytest.mark.parametrize(
    ("ahead_h", "want"),
    [(24.01, "none"), (24.0, "pre_24h"), (0.01, "pre_24h"), (0.0, "post_4h"), (-4.0, "post_4h"),
     (-4.01, "none")],
)  # fmt: skip
def test_event_window_boundaries(ahead_h: float, want: str) -> None:
    result = run("E_event_window", _calendar((10, ahead_h)), T)
    assert result == RawResult.category(want, coverage=1.0, as_of_ms=T - 10 * HOUR_MS)


def test_a_past_event_wins_over_the_next_one() -> None:
    # 事件过后日历改写为再下一个：2 小时前那次仍要从更早写入的点里认出来。
    result = run("E_event_window", _calendar((3, -2.0), (0, 20.0)), T)
    assert (result.cat, result.as_of_ms) == ("post_4h", T)


def test_a_broken_calendar_is_not_a_quiet_calendar() -> None:
    assert run("E_event_window", _calendar((48, 500.0)), T).reason == "stale_input"
    assert run("E_event_window", FakeReader(), T).reason == "no_data"
    text_only = _one("cal.next_high_ms", Point(T, T, None, "x"))
    assert run("E_event_window", text_only, T).reason == "no_data"
