"""行情类规则：15 分钟急涨急跌、强平放量。"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from market.calc.kpi import wilder_atr
from market.domain import BarHtf, Venue
from market.domain_p2 import BarAgg, LiqBucket
from market.sentinel.rules.market import liq_burst, price_spike
from market.sentinel.types import (
    SERIES_PERP_1H,
    SERIES_PERP_15M,
    Candidate,
    EngineCfg,
    Snapshot,
)

from .factories import DAY, MIN, T0, H, bar, liq, snapshot, with_rule

M15 = 15 * MIN
SPIKE_OPEN = T0 - M15


def _text(cand: Candidate) -> str:
    return " ".join((cand.title, *cand.lines, *(f"{k}={v}" for k, v in cand.kv)))


# ---------------------------------------------------------------- price_spike
def _hourly(count: int = 24, spread: float = 200.0) -> list[BarAgg]:
    """`count` 根 1H 条，每根振幅 2 × spread、收盘不变：ATR 恰为 2 × spread。"""
    return [
        bar("1h", T0 - i * H, high=97_000.0 + spread, low=97_000.0 - spread)
        for i in reversed(range(1, count + 1))
    ]


def _quarter(
    close: float, *, vol: float = 310.0, days: int = 30, base_vol: float = 100.0
) -> list[BarAgg]:
    """过去 `days` 天同一时段的 15m 条（量 `base_vol`）加上最后那根急动的条。"""
    history = [bar("15m", SPIKE_OPEN - d * DAY, vol=base_vol) for d in reversed(range(1, days + 1))]
    return [*history, bar("15m", SPIKE_OPEN, open_px=97_000.0, close=close, vol=vol)]


def _spike_snap(
    quarter: Sequence[BarAgg], hourly: Sequence[BarAgg] | None = None, ts: int = T0 + MIN
) -> Snapshot:
    series = {SERIES_PERP_15M: quarter, SERIES_PERP_1H: _hourly() if hourly is None else hourly}
    return snapshot(ts, price=quarter[-1].close, bars=series)


def test_upward_spike_reports_move_atr_multiple_and_volume(cfg: EngineCfg) -> None:
    (cand,) = price_spike(_spike_snap(_quarter(98_000.0)), None, cfg.rule("price_spike"))
    assert cand.rule_id == "price_spike"
    assert cand.dedup_key == f"price_spike:up:{SPIKE_OPEN}"
    assert (cand.dir, cand.severity, cand.price) == (1, "warn", 98_000.0)
    assert "15 分钟" in cand.title
    assert "急涨" in cand.title
    text = _text(cand)
    for part in ("+1.03%", "97,000", "98,000", "2.50 倍", "3.10 倍"):
        assert part in text, part  # 涨幅、起止价、1000 ÷ ATR 400、量能 310 ÷ 100
    assert "积累中" not in text


def test_downward_spike(cfg: EngineCfg) -> None:
    (cand,) = price_spike(_spike_snap(_quarter(96_100.0)), None, cfg.rule("price_spike"))
    assert cand.dedup_key == f"price_spike:down:{SPIKE_OPEN}"
    assert cand.dir == -1
    assert "急跌" in cand.title
    assert "-0.93%" in _text(cand)


@pytest.mark.parametrize(
    ("close", "fires"), [(97_600.0, True), (97_599.0, False), (96_400.0, True)]
)
def test_threshold_is_inclusive_at_atr_multiple(cfg: EngineCfg, close: float, fires: bool) -> None:
    """ATR 400、倍数 1.5：涨跌 600 美元恰好触发，599 不触发。"""
    got = price_spike(_spike_snap(_quarter(close)), None, cfg.rule("price_spike"))
    assert bool(got) is fires


def test_threshold_comes_from_the_rule_file(cfg: EngineCfg) -> None:
    strict = with_rule(cfg, "price_spike", params={"atr_mult": 3.0})
    snap = _spike_snap(_quarter(98_000.0))  # 2.5 倍 ATR
    assert price_spike(snap, None, strict.rule("price_spike")) == []


def test_short_history_reads_accumulating_but_still_fires(cfg: EngineCfg) -> None:
    (cand,) = price_spike(_spike_snap(_quarter(98_000.0, days=4)), None, cfg.rule("price_spike"))
    text = _text(cand)
    assert text.count("积累中") >= 2  # 7 日与 30 日两项都不足 5 天
    assert "3.10 倍" not in text


def test_seven_and_thirty_day_baselines_are_separate(cfg: EngineCfg) -> None:
    history = [
        bar("15m", SPIKE_OPEN - d * DAY, vol=100.0 if d <= 7 else 200.0)
        for d in reversed(range(1, 31))
    ]
    last = bar("15m", SPIKE_OPEN, open_px=97_000.0, close=98_000.0, vol=354.0)
    (cand,) = price_spike(_spike_snap([*history, last]), None, cfg.rule("price_spike"))
    text = _text(cand)
    assert "3.54 倍" in text  # 354 ÷ 近 7 日同时段均量 100
    assert "2.00 倍" in text  # 354 ÷ 近 30 日同时段均量 (7×100 + 23×200) ÷ 30 = 176.67


def test_volume_baseline_only_uses_the_same_time_of_day(cfg: EngineCfg) -> None:
    noisy = _quarter(98_000.0)
    noisy += [bar("15m", SPIKE_OPEN - d * DAY + M15, vol=9_999.0) for d in range(1, 31)]
    noisy.sort(key=lambda b: b.open_ms)
    (cand,) = price_spike(_spike_snap(noisy), None, cfg.rule("price_spike"))
    assert "3.10 倍" in _text(cand)


def test_too_few_hourly_bars_for_atr(cfg: EngineCfg) -> None:
    rule = cfg.rule("price_spike")
    # 最后一根 1H 条与急动窗口重叠、不参与；ATR14 需要它之前的 15 根。
    assert price_spike(_spike_snap(_quarter(98_000.0), _hourly(15)), None, rule) == []
    assert len(price_spike(_spike_snap(_quarter(98_000.0), _hourly(16)), None, rule)) == 1


def test_atr_ignores_hourly_bars_that_overlap_the_spike(cfg: EngineCfg) -> None:
    """含急动本身的那根 1H 条不进 ATR，否则急动会抬高自己的触发线。"""
    hourly = _hourly()
    hourly[-1] = bar("1h", T0 - H, high=99_500.0, low=94_500.0)  # 收盘于 T0，晚于窗口起点
    (cand,) = price_spike(_spike_snap(_quarter(98_000.0), hourly), None, cfg.rule("price_spike"))
    assert "2.50 倍" in _text(cand)


def _jagged_hourly(count: int) -> list[BarAgg]:
    """振幅逐根变化的 1H 条（收盘也在动），用来对拍 ATR。"""
    out = []
    for i in reversed(range(1, count + 1)):
        mid = 97_000.0 + 37.0 * ((i * 7) % 11)
        out.append(bar("1h", T0 - i * H, open_px=mid - 20, close=mid + 15,
                       high=mid + 90 + 13 * (i % 5), low=mid - 70 - 9 * (i % 4)))  # fmt: skip
    return out


def test_atr_matches_the_kpi_calculator_and_ignores_extra_history(cfg: EngineCfg) -> None:
    """现算的 ATR 与 KPI 条的 `wilder_atr` 同口径；只用最近 141 根，历史再长结果也不变。"""
    hourly = _jagged_hourly(400)
    prior = [b for b in hourly if b.close_ms <= SPIKE_OPEN][-141:]
    as_htf = [
        BarHtf("binance", "perp", "BTC", "1h", b.open_ms, b.open, b.high, b.low, b.close, 1.0)
        for b in prior
    ]
    expected = wilder_atr(as_htf, 14)
    assert expected is not None
    rule = with_rule(cfg, "price_spike", params={"atr_mult": 0.01}).rule("price_spike")
    quarter = _quarter(98_000.0)
    (long_history,) = price_spike(_spike_snap(quarter, hourly), None, rule)
    (short_history,) = price_spike(_spike_snap(quarter, hourly[-150:]), None, rule)
    assert dict(long_history.kv)["1H ATR"] == f"{expected:,.2f}"
    assert dict(long_history.kv)["ATR 倍数"] == f"{1000.0 / expected:.2f} 倍"
    assert long_history == short_history


def test_stale_bar_is_not_reported(cfg: EngineCfg) -> None:
    rule, quarter = cfg.rule("price_spike"), _quarter(98_000.0)
    fresh = price_spike(_spike_snap(quarter, ts=T0 + M15 - 1), None, rule)
    assert [c.dedup_key for c in fresh] == [f"price_spike:up:{SPIKE_OPEN}"]
    assert price_spike(_spike_snap(quarter, ts=T0 + M15), None, rule) == []


def test_missing_series_or_misconfigured_window(cfg: EngineCfg) -> None:
    rule = cfg.rule("price_spike")
    assert price_spike(snapshot(T0 + MIN), None, rule) == []
    only_hourly = snapshot(T0 + MIN, bars={SERIES_PERP_1H: _hourly()})
    assert price_spike(only_hourly, None, rule) == []
    odd = with_rule(cfg, "price_spike", params={"window_min": 20})
    assert price_spike(_spike_snap(_quarter(98_000.0)), None, odd.rule("price_spike")) == []


def test_wider_window_spans_several_bars(cfg: EngineCfg) -> None:
    wide = with_rule(cfg, "price_spike", params={"window_min": 30})
    quarter = [
        bar("15m", SPIKE_OPEN - M15, open_px=97_000.0, close=97_500.0),
        bar("15m", SPIKE_OPEN, open_px=97_500.0, close=98_000.0),
    ]
    (cand,) = price_spike(_spike_snap(quarter), None, wide.rule("price_spike"))
    assert "30 分钟" in cand.title
    assert "+1.03%" in _text(cand)


def test_spike_does_not_need_a_previous_snapshot(cfg: EngineCfg) -> None:
    snap, rule = _spike_snap(_quarter(98_000.0)), cfg.rule("price_spike")
    assert price_spike(snap, None, rule) == price_spike(snap, snap, rule)


# ---------------------------------------------------------------- liq_burst
WIN_START = T0 - 5 * MIN


def _baseline(
    venue: Venue, days: float = 3.0, per_side: float = 10_000.0, **flags: bool
) -> list[LiqBucket]:
    """窗口之前 `days` 天、每分钟多空各 `per_side` 美元的强平桶。"""
    minutes = int(days * 1440)
    return [
        liq(WIN_START - i * MIN, per_side, per_side, venue=venue, **flags)
        for i in reversed(range(1, minutes + 1))
    ]


def _burst(venue: Venue, long_usd: float, short_usd: float, **flags: bool) -> list[LiqBucket]:
    """最近 5 分钟、每分钟多空强平额各为给定值的五分之一。"""
    return [
        liq(WIN_START + i * MIN, long_usd / 5, short_usd / 5, venue=venue, **flags)
        for i in range(5)
    ]


def _liq_snap(buckets: Sequence[LiqBucket], ts: int = T0 + 20_000) -> Snapshot:
    ordered = tuple(sorted(buckets, key=lambda b: (b.open_ms, b.venue)))
    return snapshot(ts, liq=ordered)


def test_long_liquidation_burst(cfg: EngineCfg) -> None:
    buckets = [
        *_baseline("binance"),
        *_baseline("bybit"),
        *_burst("binance", 1_500_000.0, 60_000.0),
        *_burst("bybit", 30_000.0, 10_000.0),
    ]
    (cand,) = liq_burst(_liq_snap(buckets), None, cfg.rule("liq_burst"))
    assert cand.rule_id == "liq_burst"
    assert cand.dedup_key == f"liq_burst:long:{WIN_START}"
    assert (cand.dir, cand.severity) == (-1, "alert")
    assert "多头" in cand.title
    text = _text(cand)
    # 合计 160 万；基线 = 两所各每分钟 2 万 × 5 分钟 = 20 万 → 8 倍；多 153 万、空 7 万
    for part in ("$1.6M", "8.0 倍", "$1.5M", "$0.1M", "5 分钟", "币安", "Bybit"):
        assert part in text, part
    assert "下限估计" not in text


def test_short_liquidation_burst_points_up(cfg: EngineCfg) -> None:
    buckets = [*_baseline("binance"), *_burst("binance", 100_000.0, 2_400_000.0)]
    (cand,) = liq_burst(_liq_snap(buckets), None, cfg.rule("liq_burst"))
    assert cand.dedup_key == f"liq_burst:short:{WIN_START}"
    assert cand.dir == 1
    assert "空头" in cand.title


def test_absolute_floor_applies_even_with_a_huge_multiple(cfg: EngineCfg) -> None:
    buckets = [*_baseline("binance", per_side=100.0), *_burst("binance", 900_000.0, 0.0)]
    assert liq_burst(_liq_snap(buckets), None, cfg.rule("liq_burst")) == []  # 不到 100 万美元
    loose = with_rule(cfg, "liq_burst", params={"min_usd": 500_000})
    assert len(liq_burst(_liq_snap(buckets), None, loose.rule("liq_burst"))) == 1


@pytest.mark.parametrize(("total", "fires"), [(300_000.0, True), (299_000.0, False)])
def test_multiple_threshold_is_inclusive(cfg: EngineCfg, total: float, fires: bool) -> None:
    """基线每 5 分钟 10 万、倍数 3：30 万恰好触发。"""
    loose = with_rule(cfg, "liq_burst", params={"min_usd": 1})
    buckets = [*_baseline("binance"), *_burst("binance", total, 0.0)]
    assert bool(liq_burst(_liq_snap(buckets), None, loose.rule("liq_burst"))) is fires


def test_baseline_coverage_must_reach_min_days(cfg: EngineCfg) -> None:
    thin = [*_baseline("binance", days=1.9), *_burst("binance", 5_000_000.0, 0.0)]
    assert liq_burst(_liq_snap(thin), None, cfg.rule("liq_burst")) == []
    enough = [*_baseline("binance", days=2.0), *_burst("binance", 5_000_000.0, 0.0)]
    assert len(liq_burst(_liq_snap(enough), None, cfg.rule("liq_burst"))) == 1


def test_incomplete_buckets_stay_out_of_the_baseline(cfg: EngineCfg) -> None:
    gappy = [*_baseline("binance", days=2.5), *_burst("binance", 2_000_000.0, 0.0)]
    # 再往前 3 天全是断线时的残桶，金额巨大：既不能凑覆盖天数，也不能抬高基线。
    broken = [
        liq(WIN_START - int(2.5 * 1440) * MIN - i * MIN, 9e9, 9e9, complete=False)
        for i in range(1, 3 * 1440)
    ]
    (cand,) = liq_burst(_liq_snap([*broken, *gappy]), None, cfg.rule("liq_burst"))
    assert "20.0 倍" in _text(cand)  # 200 万 ÷ (每分钟 2 万 × 5)


def test_venue_without_baseline_is_left_out_of_both_sides(cfg: EngineCfg) -> None:
    buckets = [
        *_baseline("binance"),
        *_burst("binance", 1_200_000.0, 0.0),
        *_burst("bybit", 0.0, 50_000_000.0),  # 刚接入、没有基线：不计入
    ]
    (cand,) = liq_burst(_liq_snap(buckets), None, cfg.rule("liq_burst"))
    assert cand.dedup_key == f"liq_burst:long:{WIN_START}"
    text = _text(cand)
    assert "$1.2M" in text
    assert "Bybit" not in text


def test_sampled_stream_is_labelled_lower_bound(cfg: EngineCfg) -> None:
    buckets = [
        *_baseline("binance", lower_bound=True),
        *_burst("binance", 2_000_000.0, 0.0, lower_bound=True),
    ]
    (cand,) = liq_burst(_liq_snap(buckets), None, cfg.rule("liq_burst"))
    assert "下限估计" in _text(cand)


def test_window_follows_the_round_minute(cfg: EngineCfg) -> None:
    buckets = [*_baseline("binance"), *_burst("binance", 2_000_000.0, 0.0)]
    rule = cfg.rule("liq_burst")
    assert [c.dedup_key for c in liq_burst(_liq_snap(buckets, T0 + 59_999), None, rule)] == [
        f"liq_burst:long:{WIN_START}"
    ]
    # 下一分钟窗口右移一格：键变了，重复提醒交给规则冷却去压。
    (moved,) = liq_burst(_liq_snap(buckets, T0 + MIN), None, rule)
    assert moved.dedup_key == f"liq_burst:long:{WIN_START + MIN}"
    assert liq_burst(_liq_snap(buckets, T0 + 6 * MIN), None, rule) == []  # 窗口里已经没有桶


def test_no_liquidation_data(cfg: EngineCfg) -> None:
    rule = cfg.rule("liq_burst")
    assert liq_burst(snapshot(T0), None, rule) == []
    assert liq_burst(_liq_snap(_baseline("binance")), None, rule) == []


def test_zero_volume_baseline_reads_accumulating(cfg: EngineCfg) -> None:
    quiet = _spike_snap(_quarter(98_000.0, base_vol=0.0))
    (cand,) = price_spike(quiet, None, cfg.rule("price_spike"))
    assert _text(cand).count("积累中") >= 2
