"""持仓与杠杆族：OI、四象限、多空比、强平、被套净偏向的手算夹具。费率与基差另有文件。"""

from __future__ import annotations

import pytest

from quant.factors.spec import RawResult
from quant.series import HOUR_MS, MINUTE_MS, Bar, Point

from .fakes import BarKey, FakeReader, make_bar
from .pose_world import OFFICIAL as T
from .pose_world import run, snap

OI = "oi_base:bybit"
H1: BarKey = ("binance", "perp", "1h")
M15 = 15 * MINUTE_MS


def _oi(*pairs: tuple[int, float]) -> dict[str, tuple[Point, ...]]:
    """（距 t 多少分钟之前, OI）。"""
    return {OI: tuple(snap(T - ago * MINUTE_MS, v) for ago, v in sorted(pairs, reverse=True))}


@pytest.mark.parametrize(("factor_id", "hours"), [("P_oi_chg_4h", 4), ("P_oi_chg_24h", 24)])
def test_oi_change_is_a_percentage_of_the_earlier_value(factor_id: str, hours: int) -> None:
    reader = FakeReader(point_series=_oi((hours * 60, 50_000.0), (0, 51_000.0)))
    result = run(factor_id, reader, T)
    assert result.raw == pytest.approx(2.0)
    assert (result.coverage, result.as_of_ms) == (1.0, T)


def test_oi_change_looks_back_within_the_tolerance_and_never_forward() -> None:
    inside = FakeReader(point_series=_oi((249, 100.0), (9, 90.0)))
    result = run("P_oi_chg_4h", inside, T)
    assert result.raw == pytest.approx(-10.0)
    assert result.as_of_ms == T - 9 * MINUTE_MS
    # 4 小时前那一刻之后 1 分钟才有的点不能顶替。
    later = run("P_oi_chg_4h", FakeReader(point_series=_oi((239, 100.0), (0, 90.0))), T)
    assert (later.raw, later.reason, later.coverage) == (None, "low_coverage", 0.5)
    stale = run("P_oi_chg_4h", FakeReader(point_series=_oi((240, 100.0), (10, 90.0))), T)
    assert (stale.raw, stale.reason) == (None, "stale_input")


def test_oi_change_from_zero_is_undefined() -> None:
    result = run("P_oi_chg_4h", FakeReader(point_series=_oi((240, 0.0), (0, 90.0))), T)
    assert (result.raw, result.reason) == (None, "zero_dispersion")


# ------------------------------------------------------------------ 四象限（P1 归因用例的抄本）
def _hours(px_dir: int, cvd_dir: int, hours: int = 4, coverage: float = 1.0) -> tuple[Bar, ...]:
    """`hours` 根 1h 条：只有最后一根的收盘偏离首根开盘；CVD 全部落在第一根。"""
    bars = []
    for k in range(hours):
        base = make_bar(T - (hours - k) * HOUR_MS, 60_000.0, vol=4.0, buy=2.0, coverage=coverage)
        close = 60_000.0 + (50.0 * px_dir if k == hours - 1 else 0.0)
        buy = 2.0 + (cvd_dir if k == 0 else 0)
        bars.append(
            Bar(base.open_ms, base.close_ms, 60_000.0, 60_100.0, 59_900.0, close, 4.0, buy,
                4.0 - buy, coverage)
        )  # fmt: skip
    return tuple(bars)


def _quadrant(
    d_oi: float, px_dir: int, cvd_dir: int, *, bars: tuple[Bar, ...] | None = None, **changes: float
) -> RawResult:
    reader = FakeReader(
        bar_series={H1: _hours(px_dir, cvd_dir) if bars is None else bars},
        point_series=_oi((240, 1_000.0), (0, 1_000.0 + d_oi)),
    )
    return run("P_oi_px_quadrant", reader, T, **changes)


@pytest.mark.parametrize(
    ("d_oi", "px_dir", "cvd_dir", "want"),
    [
        (7.0, 1, 1, "open_long"),
        (-7.0, -1, -1, "close_long"),
        (7.0, -1, -1, "open_short"),
        (-7.0, 1, 1, "close_short"),
        (7.0, 1, -1, "unknown"),  # CVD 与价格相反
        (-7.0, -1, 1, "unknown"),
        (7.0, 0, 1, "unknown"),  # 价格没动
        (7.0, 1, 0, "open_long"),  # CVD 恰好为 0 不算相反
        (0.0, 1, 1, "unknown"),  # OI 没动
    ],
)
def test_quadrant_follows_the_hourly_attribution_rules(
    d_oi: float, px_dir: int, cvd_dir: int, want: str
) -> None:
    assert _quadrant(d_oi, px_dir, cvd_dir) == RawResult.category(want, coverage=1.0, as_of_ms=T)


@pytest.mark.parametrize(("d_oi", "want"), [(4.999, "unknown"), (5.0, "open_long")])
def test_quadrant_flat_threshold_is_configurable(d_oi: float, want: str) -> None:
    assert _quadrant(d_oi, 1, 1, flat_oi_base=5.0).cat == want


def test_quadrant_needs_flow_in_every_part_of_the_window() -> None:
    full = _hours(1, 1)
    no_flow = make_bar(full[1].open_ms, 60_000.0, buy=None)
    for bars in (
        (full[0], *full[2:]),  # 缺一小时
        full[1:],  # 缺首格
        full[:-1],  # 缺末格：不往前挪
        (full[0], no_flow, *full[2:]),  # 有价没有买卖量
        (full[0], *_hours(1, 1, coverage=0.8)[1:2], *full[2:]),  # 停机分钟太多
    ):
        result = _quadrant(7.0, 1, 1, bars=bars)
        assert (result.cat, result.reason, result.coverage) == (None, "low_coverage", 0.75)
    assert _quadrant(7.0, 1, 1, bars=()).reason == "no_data"


def test_quadrant_direction_needs_both_edges_even_when_coverage_is_enough() -> None:
    day = _hours(1, 1, hours=24)
    oi = _oi((24 * 60, 1_000.0), (0, 1_007.0))
    for bars, want in ((day, None), (day[:10] + day[11:], None), (day[1:], "low_coverage"),
                       (day[:-1], "low_coverage")):  # fmt: skip
        reader = FakeReader(bar_series={H1: bars}, point_series=oi)
        result = run("P_oi_px_quadrant", reader, T, window_h=24)
        assert result.reason == want
        assert result.coverage == pytest.approx(len(bars) / 24)


# ------------------------------------------------------------------ OI ÷ 成交额
def _turnover(hours: int = 24, vol: float = 100.0) -> dict[BarKey, tuple[Bar, ...]]:
    hourly = tuple(make_bar(T - k * HOUR_MS, 50_000.0, vol=vol) for k in range(hours, 0, -1))
    last = make_bar(T - M15, 60_000.0, tf="15m")
    return {H1: hourly, ("binance", "perp", "15m"): (last,)}


def _oi_to_vol(bars: dict[BarKey, tuple[Bar, ...]]) -> RawResult:
    return run("P_oi_to_vol", FakeReader(bar_series=bars, point_series=_oi((0, 4_000.0))), T)


def test_oi_to_volume_uses_each_hours_own_price() -> None:
    # 4,000 BTC × 60,000 ÷（24 小时 × 100 BTC × 50,000）= 2.0
    result = _oi_to_vol(_turnover())
    assert result.raw == pytest.approx(2.0)
    assert (result.coverage, result.as_of_ms) == (1.0, T)


def test_oi_to_volume_coverage_and_zero_turnover() -> None:
    enough = _oi_to_vol(_turnover(22))
    assert enough.coverage == pytest.approx(22 / 24)
    assert enough.raw == pytest.approx(2.0 * 24 / 22)  # 不按比例放大
    short = _oi_to_vol(_turnover(21))
    assert (short.raw, short.reason) == (None, "low_coverage")
    assert _oi_to_vol(_turnover(vol=0.0)).reason == "zero_dispersion"


# ------------------------------------------------------------------ 多空比
def test_long_short_ratios_and_their_quotient() -> None:
    top, everyone = snap(T - 5 * MINUTE_MS, 1.5), snap(T - 10 * MINUTE_MS, 2.0)
    reader = FakeReader(
        point_series={"ls.top_pos:binance": (top,), "ls.global_acct:binance": (everyone,)}
    )
    assert run("P_ls_top_pos", reader, T) == RawResult.ok(
        1.5, coverage=1.0, as_of_ms=T - 5 * MINUTE_MS
    )
    assert run("P_ls_global", reader, T).raw == 2.0
    div = run("P_ls_div", reader, T)
    assert (div.raw, div.as_of_ms) == (0.75, T - 5 * MINUTE_MS)
    later = T + HOUR_MS
    assert {run(i, reader, later).reason for i in ("P_ls_top_pos", "P_ls_global", "P_ls_div")} == {
        "stale_input"
    }


def test_ratio_against_zero_is_undefined() -> None:
    series = {"ls.top_pos:binance": (snap(T, 1.5),), "ls.global_acct:binance": (snap(T, 0.0),)}
    reader = FakeReader(point_series=series)
    assert run("P_ls_div", reader, T).reason == "zero_dispersion"


# ------------------------------------------------------------------ 强平失衡
def _liq(
    minutes: range = range(60), *, longs: float = 100.0, shorts: float = 300.0
) -> dict[str, tuple[Point, ...]]:
    def series(value: float, only: range = minutes) -> tuple[Point, ...]:
        start = T - HOUR_MS
        return tuple(
            Point(start + m * MINUTE_MS, start + (m + 1) * MINUTE_MS, value, None) for m in only
        )

    return {
        "liq_long_usd:binance": series(longs),
        "liq_short_usd:binance": series(shorts),
        "liq_long_usd:bybit": series(0.0),
        "liq_short_usd:bybit": series(0.0),
    }


def test_liquidation_imbalance_is_positive_when_shorts_are_squeezed() -> None:
    result = run("P_liq_imb_1h", FakeReader(point_series=_liq()), T)
    assert result == RawResult.ok(0.5, coverage=1.0, as_of_ms=T)  # (300 − 100) ÷ 400


def test_liquidation_minutes_need_every_venue() -> None:
    series = _liq()
    partial = {**series, "liq_long_usd:bybit": series["liq_long_usd:bybit"][6:]}
    result = run("P_liq_imb_1h", FakeReader(point_series=partial), T)
    assert (result.raw, result.coverage) == (0.5, 0.9)
    fewer = {**series, "liq_long_usd:bybit": series["liq_long_usd:bybit"][7:]}
    result = run("P_liq_imb_1h", FakeReader(point_series=fewer), T)
    assert (result.raw, result.reason) == (None, "low_coverage")
    assert result.coverage == pytest.approx(53 / 60)
    only_one = {k: v for k, v in series.items() if k.endswith("binance")}
    result = run("P_liq_imb_1h", FakeReader(point_series=only_one), T)
    assert (result.reason, result.coverage) == ("low_coverage", 0.0)


def test_a_quiet_hour_is_not_a_zero_reading() -> None:
    result = run("P_liq_imb_1h", FakeReader(point_series=_liq(longs=0.0, shorts=0.0)), T)
    assert (result.raw, result.reason, result.coverage) == (None, "zero_dispersion", 1.0)
    old = run("P_liq_imb_1h", FakeReader(point_series=_liq()), T + 2 * HOUR_MS)
    assert old.reason == "stale_input"


# ------------------------------------------------------------------ 被套净偏向
def test_trap_net_share_is_read_from_the_exact_grid_slot() -> None:
    metric = "p2.trap.net_share"
    reader = FakeReader(point_series={metric: (snap(T - HOUR_MS, -0.01), snap(T, 0.02))})
    assert run("P_trap_net", reader, T) == RawResult.ok(0.02, coverage=1.0, as_of_ms=T)
    gap = FakeReader(point_series={metric: (snap(T - HOUR_MS, -0.01),)})
    assert run("P_trap_net", gap, T).reason == "stale_input"
