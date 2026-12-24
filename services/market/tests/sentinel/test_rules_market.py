"""行情类规则：15 分钟急涨急跌、强平放量。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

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


def _volume_words(cand: Candidate) -> list[str]:
    """要点里关于量能强弱的那一句；没有就是空。"""
    return [line for line in cand.lines if any(w in line for w in ("放量", "缩量", "相近"))]


@pytest.mark.parametrize(
    ("vol", "said"),
    [(150.0, "放量"), (149.0, "量能与平时相近"), (100.0, "量能与平时相近"),
     (99.0, "缩量，先观察"), (0.0, "缩量，先观察")],
)  # fmt: skip
def test_the_move_says_whether_volume_came_with_it(cfg: EngineCfg, vol: float, said: str) -> None:
    snap = _spike_snap(_quarter(98_000.0, vol=vol))
    (cand,) = price_spike(snap, None, cfg.rule("price_spike"))
    assert _volume_words(cand) == [f"{said}（对比近 30 日同时段均量）"]


def test_volume_wording_follows_the_thirty_day_baseline(cfg: EngineCfg) -> None:
    """近 7 日刚好清淡时，对比 7 日会把普通的量说成放量；强弱只看更长的那条基线。"""
    history = [
        bar("15m", SPIKE_OPEN - d * DAY, vol=100.0 if d <= 7 else 400.0)
        for d in reversed(range(1, 31))
    ]
    last = bar("15m", SPIKE_OPEN, open_px=97_000.0, close=98_000.0, vol=200.0)
    (cand,) = price_spike(_spike_snap([*history, last]), None, cfg.rule("price_spike"))
    assert _volume_words(cand) == ["缩量，先观察（对比近 30 日同时段均量）"]  # 200 ÷ 330


def test_without_volume_data_nothing_is_said_about_volume(cfg: EngineCfg) -> None:
    rule = cfg.rule("price_spike")
    for quarter in (_quarter(98_000.0, days=4), _quarter(98_000.0, base_vol=0.0)):
        (cand,) = price_spike(_spike_snap(quarter), None, rule)
        assert _volume_words(cand) == []


def test_volume_thresholds_come_from_the_rule_file(cfg: EngineCfg) -> None:
    loose = with_rule(cfg, "price_spike", params={"vol_hot": 4.0, "vol_thin": 3.5})
    (cand,) = price_spike(_spike_snap(_quarter(98_000.0)), None, loose.rule("price_spike"))
    assert _volume_words(cand)[0].startswith("缩量，先观察")  # 3.1 倍 < 3.5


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


# ---------------------------------------------------------------- liq_burst：30 日倍数与多空占比
def _long_line(cand: Candidate) -> bool:
    return "近 30 日" in _text(cand)


def test_thirty_day_multiple_appears_once_the_history_is_long_enough(cfg: EngineCfg) -> None:
    quiet = [  # 30 日窗口里、7 日之外的那 23 天：每分钟只有 2 千
        liq(WIN_START - i * MIN, 1_000.0, 1_000.0)
        for i in reversed(range(7 * 1440 + 1, 30 * 1440 + 1))
    ]
    buckets = [*quiet, *_baseline("binance", days=7.0), *_burst("binance", 2_000_000.0, 0.0)]
    (cand,) = liq_burst(_liq_snap(buckets), None, cfg.rule("liq_burst"))
    # 7 日：每分钟 2 万 × 5 = 10 万 → 20 倍；30 日：每分钟 (7×2 万 + 23×2 千) ÷ 30 = 6200 → 64.5 倍
    assert "近 7 日同长度窗口均值的 20.0 倍、近 30 日的 64.5 倍" in cand.lines[0]
    assert dict(cand.kv)["近 30 日倍数"] == "64.5 倍"


@pytest.mark.parametrize(("days", "shown"), [(27.0, True), (26.9, False), (7.0, False)])
def test_thirty_day_multiple_is_left_out_when_the_history_is_short(
    cfg: EngineCfg, days: float, shown: bool
) -> None:
    buckets = [*_baseline("binance", days=days), *_burst("binance", 2_000_000.0, 0.0)]
    (cand,) = liq_burst(_liq_snap(buckets), None, cfg.rule("liq_burst"))
    assert _long_line(cand) is shown  # 不足时整项都不出现，也不写「积累中」
    assert ("近 30 日倍数" in dict(cand.kv)) is shown


def test_thirty_day_multiple_needs_every_counted_venue(cfg: EngineCfg) -> None:
    """两个倍数必须是同一组场所：有一家不够 30 日，就不拿另一家的基线去除两家的合计。"""
    burst = [*_burst("binance", 2_000_000.0, 0.0), *_burst("bybit", 1_000_000.0, 0.0)]
    rule = cfg.rule("liq_burst")
    mixed = [*_baseline("binance", days=30.0), *_baseline("bybit", days=3.0), *burst]
    (cand,) = liq_burst(_liq_snap(mixed), None, rule)
    assert dict(cand.kv)["场所"] == "币安 + Bybit"
    assert not _long_line(cand)
    alone = [*_baseline("binance", days=30.0), *burst]  # Bybit 连 7 日口径都不够：两边都不计它
    (only,) = liq_burst(_liq_snap(alone), None, rule)
    assert dict(only.kv)["近 30 日倍数"] == dict(only.kv)["倍数"] == "20.0 倍"


@pytest.mark.parametrize(("days", "said"), [(30.0, "下限估计"), (20.0, "按强平流逐条累计")])
def test_older_sampled_buckets_count_only_when_the_thirty_day_figure_is_shown(
    cfg: EngineCfg, days: float, said: str
) -> None:
    """口径说明跟着实际用到的桶走：7 日之前的抽样桶，只有写出 30 日倍数时才算用到。"""
    week_ago = WIN_START - 7 * DAY
    history = [
        b if b.open_ms >= week_ago else replace(b, lower_bound=True)
        for b in _baseline("binance", days=days)
    ]
    snap = _liq_snap([*history, *_burst("binance", 2_000_000.0, 0.0)])
    (cand,) = liq_burst(snap, None, cfg.rule("liq_burst"))
    assert _long_line(cand) is (days >= 27)
    assert dict(cand.kv)["口径"].startswith(said)


def test_an_all_zero_long_baseline_is_not_divided_by(cfg: EngineCfg) -> None:
    buckets = [
        *_baseline("binance", days=30.0, per_side=0.0), *_burst("binance", 2_000_000.0, 0.0),
    ]  # fmt: skip
    (cand,) = liq_burst(_liq_snap(buckets), None, cfg.rule("liq_burst"))
    assert "基线为零" in cand.lines[0]
    assert not _long_line(cand)


@pytest.mark.parametrize(
    ("long_usd", "short_usd", "said"),
    [
        (2_000_000.0, 0.0, "以多头被动平仓为主"),
        (1_300_000.0, 700_000.0, "以多头被动平仓为主"),  # 恰好 65%
        (1_290_000.0, 710_000.0, "多空都有"),
        (1_000_000.0, 1_000_000.0, "多空都有"),
        (710_000.0, 1_290_000.0, "多空都有"),
        (700_000.0, 1_300_000.0, "以空头被动平仓为主"),
        (0.0, 2_000_000.0, "以空头被动平仓为主"),
    ],
)
def test_the_side_that_was_closed_out_is_named_by_its_share(
    cfg: EngineCfg, long_usd: float, short_usd: float, said: str
) -> None:
    buckets = [*_baseline("binance"), *_burst("binance", long_usd, short_usd)]
    (cand,) = liq_burst(_liq_snap(buckets), None, cfg.rule("liq_burst"))
    assert cand.lines[1].endswith(f"，{said}")
    assert dict(cand.kv)["性质"] == said


def test_nothing_liquidated_at_all_does_not_divide_by_zero(cfg: EngineCfg) -> None:
    loose = with_rule(cfg, "liq_burst", params={"min_usd": 0})
    buckets = [*_baseline("binance", per_side=0.0), *_burst("binance", 0.0, 0.0)]
    for cand in liq_burst(_liq_snap(buckets), None, loose.rule("liq_burst")):
        assert dict(cand.kv)["性质"] == "多空都有"


def test_zero_volume_baseline_reads_accumulating(cfg: EngineCfg) -> None:
    quiet = _spike_snap(_quarter(98_000.0, base_vol=0.0))
    (cand,) = price_spike(quiet, None, cfg.rule("price_spike"))
    assert _text(cand).count("积累中") >= 2
