"""派生指标：OI 变化、基差、回撤、3 日最大涨幅、4h 涨跌。"""

import pytest

from squeeze.domain import DeepRow, Kline, OiPoint
from squeeze.metrics import (
    basis_pct,
    chg_4h_pct,
    compute_metrics,
    drawdown_7d_pct,
    max_3d_gain_30d_pct,
    oi_change_pct,
)
from squeeze.testing import DAY_MS, HOUR_MS, make_daily, make_klines, make_market, make_oi_hist

NOW = 1_800_000_000_000


def test_oi_change_from_hourly_history() -> None:
    hist = make_oi_hist(NOW, 7e6, 10e6, 15e6)
    assert oi_change_pct(hist, 24) == pytest.approx(50.0)
    assert oi_change_pct(hist, 48) == pytest.approx(114.29)


def test_oi_change_needs_a_point_near_the_reference_time() -> None:
    hist = make_oi_hist(NOW, 7e6, 10e6, 15e6)
    assert oi_change_pct(hist[-20:], 24) is None
    assert oi_change_pct((), 24) is None
    sparse = (OiPoint(NOW - 26 * HOUR_MS, 1e6), OiPoint(NOW, 2e6))
    assert oi_change_pct(sparse, 24) is None
    near = (OiPoint(NOW - 24 * HOUR_MS - 60_000, 1e6), OiPoint(NOW, 2e6))
    assert oi_change_pct(near, 24) == pytest.approx(100.0)
    assert oi_change_pct((OiPoint(NOW - 24 * HOUR_MS, 0.0), OiPoint(NOW, 2e6)), 24) is None


def test_basis() -> None:
    assert basis_pct(0.995, 1.0) == pytest.approx(-0.5)
    assert basis_pct(None, 1.0) is None
    assert basis_pct(1.0, None) is None
    assert basis_pct(1.0, 0.0) is None


def test_drawdown_uses_last_seven_closed_days_and_current_price() -> None:
    daily = make_daily(NOW, [1.0] * 22 + [5.0] + [1.3, 1.2, 1.1, 1.0, 1.0, 1.0, 1.0])
    # 收盘 5.0 那根在 7 日窗口之外，但窗口内第一根的开盘价（= 上一根收盘）仍是 5.0
    assert drawdown_7d_pct(1.0, daily) == pytest.approx(-80.0)
    flat = make_daily(NOW, [1.0] * 10)
    assert drawdown_7d_pct(1.0, flat) == pytest.approx(0.0)
    assert drawdown_7d_pct(1.5, flat) == pytest.approx(0.0)  # 新高：回撤为 0，不为正
    assert drawdown_7d_pct(0.8, flat) == pytest.approx(-20.0)
    assert drawdown_7d_pct(1.0, flat[:6]) is None


def test_max_3d_gain_scans_thirty_days() -> None:
    closes = [0.5] * 20 + [0.7, 1.0, 1.3] + [1.2] * 7
    assert max_3d_gain_30d_pct(make_daily(NOW, closes)) == pytest.approx(160.0)
    assert max_3d_gain_30d_pct(make_daily(NOW, [1.0, 0.9, 0.8, 0.7])) == pytest.approx(-20.0)
    assert max_3d_gain_30d_pct(make_daily(NOW, [1.0, 1.0])) is None
    old_pump = [0.5, 0.7, 1.0, 1.3] + [1.3] * 30
    assert max_3d_gain_30d_pct(make_daily(NOW, old_pump)) == pytest.approx(0.0)


def test_chg_4h_interpolates_reference_price_inside_last_closed_bar() -> None:
    four_h = 4 * HOUR_MS
    close_ms = NOW - HOUR_MS  # 最近一根 4h K 线 1 小时前收盘
    bars = make_klines(close_ms - 2 * four_h, [1.0, 2.0], step_ms=four_h)
    # 4 小时前落在最后一根（1.0 → 2.0）的 1/4 处，参考价 1.25
    assert chg_4h_pct(2.5, bars, NOW) == pytest.approx(100.0)
    assert chg_4h_pct(2.5, bars, close_ms) == pytest.approx(150.0)  # 刚收盘：参考价 = 开盘价


def test_chg_4h_rejects_stale_or_missing_bars() -> None:
    four_h = 4 * HOUR_MS
    bars = make_klines(NOW - 2 * four_h, [1.0, 2.0], step_ms=four_h)
    assert chg_4h_pct(2.0, bars, NOW + four_h) is None  # 最后一根已不覆盖「4 小时前」
    # 「现在」早于最后一根的收盘（一轮扫描跨过 4h 整点）：回退到覆盖「4 小时前」的上一根
    assert chg_4h_pct(2.0, bars, NOW - HOUR_MS) == pytest.approx(100.0)
    assert chg_4h_pct(2.0, (), NOW) is None
    zero = (Kline(open_ms=NOW - four_h, open=0.0, high=0.0, low=0.0, close=0.0),)
    assert chg_4h_pct(2.0, zero, NOW) is None


def test_chg_4h_prefers_the_real_price_over_the_estimate() -> None:
    four_h = 4 * HOUR_MS
    bars = make_klines(NOW - HOUR_MS - 2 * four_h, [1.0, 2.0], step_ms=four_h)
    assert chg_4h_pct(2.5, bars, NOW, past_price=2.0) == pytest.approx(25.0)
    assert chg_4h_pct(2.5, (), NOW, past_price=2.0) == pytest.approx(25.0)
    for useless in (None, 0.0):  # 没有真实价就退回按 K 线估算
        assert chg_4h_pct(2.5, bars, NOW, past_price=useless) == pytest.approx(100.0)


def test_compute_metrics_combines_and_rounds() -> None:
    market = make_market(vol_24h_usd=100e6, mark_price=0.995, index_price=1.0)
    deep = DeepRow(
        exchange="binance",
        inst_id=market.inst_id,
        oi_usd=15e6,
        oi_hist=make_oi_hist(NOW, 7e6, 10e6, 15e6),
        top_ls=1.8,
        glb_ls=0.9,
        klines_1d=make_daily(NOW - NOW % DAY_MS, [1.0] * 30),
    )
    m = compute_metrics(market, deep, NOW)
    assert (m.oi_m, m.oi_vol_ratio) == (15.0, 0.15)
    assert (m.doi_24h_pct, m.doi_48h_pct) == (50.0, 114.29)
    assert (m.basis_pct, m.ls_div) == (-0.5, 2.0)
    assert (m.dd_7d_pct, m.max_3d_30d_pct, m.chg_4h_pct) == (0.0, 0.0, None)


def test_compute_metrics_with_empty_deep_row() -> None:
    market = make_market(vol_24h_usd=0.0)
    m = compute_metrics(market, DeepRow(exchange="binance", inst_id=market.inst_id), NOW)
    assert m.oi_m is None
    assert m.oi_vol_ratio is None
    assert m.ls_div is None
    assert m.doi_24h_pct is None
    with_oi = DeepRow(exchange="binance", inst_id=market.inst_id, oi_usd=1e6, top_ls=1.0, glb_ls=0)
    m2 = compute_metrics(market, with_oi, NOW)
    assert m2.oi_m == 1.0
    assert m2.oi_vol_ratio is None  # 成交额为 0，比值无意义
    assert m2.ls_div is None


def test_oi_falls_back_to_latest_history_point() -> None:
    market = make_market(vol_24h_usd=100e6)
    deep = DeepRow(
        exchange="binance", inst_id=market.inst_id, oi_hist=make_oi_hist(NOW, 1e6, 2e6, 4e6)
    )
    assert compute_metrics(market, deep, NOW).oi_m == 4.0


# ---------------------------------------------------------------- C-05 / C-06


def _bar(open_ms: int, high: float) -> Kline:
    return Kline(open_ms=open_ms, open=1.0, high=high, low=1.0, close=1.0)


def test_drawdown_peak_includes_todays_closed_4h_highs() -> None:
    """当日冲高回落：已收盘日线看不到今天的高点，要并入最后一根日线收盘之后的 4h K 线高点。"""
    day_close = NOW - NOW % DAY_MS
    daily = make_daily(day_close, [1.0] * 30)
    today = (_bar(day_close, 2.0), _bar(day_close + 4 * HOUR_MS, 1.6))
    assert drawdown_7d_pct(1.5, daily) == pytest.approx(0.0)
    assert drawdown_7d_pct(1.5, daily, klines_4h=today) == pytest.approx(-25.0)
    # 最后一根日线收盘之前的 4h K 线已经含在日线里（且可能早于 7 日窗口），不重复计入
    yesterday = (_bar(day_close - 4 * HOUR_MS, 9.0),)
    assert drawdown_7d_pct(1.5, daily, klines_4h=yesterday) == pytest.approx(0.0)


def test_compute_metrics_feeds_4h_bars_into_drawdown() -> None:
    day_close = NOW - NOW % DAY_MS
    market = make_market(price=1.5)
    deep = DeepRow(
        exchange="binance",
        inst_id=market.inst_id,
        klines_1d=make_daily(day_close, [1.0] * 30),
        klines_4h=(_bar(day_close, 2.0),),
    )
    assert compute_metrics(market, deep, NOW).dd_7d_pct == pytest.approx(-25.0)


def test_chg_4h_falls_back_to_the_bar_that_covers_four_hours_ago() -> None:
    """扫描 07:59 开始、08:01 才拉到 04:00–08:00 这根：「4 小时前」落在上一根里，不能返回 None。"""
    four_h = 4 * HOUR_MS
    eight = NOW - NOW % four_h  # 某个 4h 整点
    bars = make_klines(eight - 2 * four_h, [1.0, 2.0], step_ms=four_h)  # 00–04 收 1.0，04–08 收 2.0
    started = eight - 60_000  # 07:59
    # 4 小时前 = 03:59，落在第一根（开 1.0 收 1.0）内 → 参考价 1.0
    assert chg_4h_pct(2.0, bars, started) == pytest.approx(100.0)


def test_chg_4h_still_none_when_no_bar_covers_the_reference_time() -> None:
    four_h = 4 * HOUR_MS
    bars = make_klines(NOW - 2 * four_h, [1.0, 2.0], step_ms=four_h)
    assert chg_4h_pct(2.0, bars, NOW - 2 * four_h) is None  # 「4 小时前」早于所有 K 线
