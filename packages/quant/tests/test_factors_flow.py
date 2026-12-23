"""资金流族 `F_`：手算 / 对照实现夹具，以及每个因子的缺数据行为。"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence

import pytest

from quant.factors.spec import RawResult
from quant.rules import RulesError
from quant.series import HOUR_MS, TF_MS, Bar, Point

from .fakes import BarKey, FakeReader
from .flow_vol_helpers import (
    PERP,
    SPOT,
    T,
    assert_missing,
    bar,
    hours,
    noise,
    reader_of,
    run,
    value,
    without,
)

M15 = TF_MS["15m"]
MONTH_H = 31 * 24
CB: BarKey = ("coinbase", "spot", "15m")
BN: BarKey = ("binance", "spot", "15m")


# ---------------------------------------------------------------- 原样读 P2 助推因子
@pytest.mark.parametrize("name", ["F_zperp_24h", "F_zperp_7d", "F_spot_perp24"])
def test_booster_is_read_only_from_the_exact_grid_slot(name: str) -> None:
    metric = f"p2.booster.{name}"
    before = Point(T - HOUR_MS, T - HOUR_MS, -1.0, None)
    now = Point(T, T, 1.25, None)
    result = run(name, reader_of(points={metric: (before, now)}))
    assert result == RawResult.ok(1.25, coverage=1.0, as_of_ms=T)
    # 这一格没写：不拿上一格顶替。
    assert_missing(run(name, reader_of(points={metric: (before,)})), "stale_input")
    assert_missing(run(name, reader_of()), "no_data")
    zero = run(name, reader_of(points={metric: (Point(T, T, 0.0, None),)}))
    assert value(zero) == 0.0  # 真实读到的 0 不是缺数据


def test_booster_without_a_number_is_missing() -> None:
    odd = {"p2.booster.F_zperp_24h": (Point(T, T, None, "文本"),)}
    assert_missing(run("F_zperp_24h", reader_of(points=odd)), "no_data")


# ---------------------------------------------------------------- flow_net_z
def naive_z(bars: Sequence[Bar], window_h: int, base_days: int) -> float:
    """对照实现：逐个窗口直接求和，再算 z（总体标准差）。"""

    def total(end_ms: int) -> float:
        return math.fsum(
            b.net_base or 0.0 for b in bars if end_ms - window_h * HOUR_MS <= b.open_ms < end_ms
        )

    base = [total(T - k * HOUR_MS) for k in range(1, (base_days + 1) * 24 - window_h + 1)]
    return (total(T) - math.fsum(base) / len(base)) / statistics.pstdev(base)


def test_net_z_matches_a_hand_case() -> None:
    # base_days=1、1 小时窗口：48 格，基线 47 格里 24 个 +1、23 个 −1，当前格 +5。
    bars = hours(48, net=lambda k: 5.0 if k == 1 else (1.0 if k % 2 == 0 else -1.0))
    mean = 1 / 47
    std = math.sqrt(1 - mean**2)
    result = run("F_zspot_24h", reader_of({SPOT: bars}), window_h=1, base_days=1, min_base_days=1)
    assert value(result) == pytest.approx((5 - mean) / std, rel=1e-12)
    assert (result.coverage, result.as_of_ms) == (1.0, T)


def test_net_z_matches_a_brute_force_reference_over_a_month() -> None:
    bars = hours(MONTH_H + 50, net=noise(3), vol=lambda k: 60.0)  # 多给的旧数据不许影响结果
    result = run("F_zspot_24h", reader_of({SPOT: bars}))
    assert value(result) == pytest.approx(naive_z(bars, 24, 30), rel=1e-9)
    assert value(run("F_zspot_24h", reader_of({SPOT: bars[50:]}))) == result.raw


def test_net_z_window_with_too_few_hours_is_missing_not_shifted() -> None:
    bars = hours(MONTH_H, net=noise(4), vol=lambda k: 60.0)
    ok = run("F_zspot_24h", reader_of({SPOT: without(bars, 1, 7)}))  # 22/24 ≥ 0.9
    assert ok.coverage == pytest.approx(22 / 24)
    assert ok.reason is None
    assert ok.as_of_ms == T - HOUR_MS
    short = run("F_zspot_24h", reader_of({SPOT: without(bars, 1, 7, 9)}))
    assert_missing(short, "low_coverage")
    assert short.coverage == pytest.approx(21 / 24)
    assert short.as_of_ms == T - HOUR_MS


def test_net_z_drops_thin_baseline_windows_instead_of_scaling_them() -> None:
    """基线中间断 3 小时：碰到缺口的窗口整段作废，剩下的窗口逐个等于直接求和。"""
    bars = hours(MONTH_H, net=noise(5), vol=lambda k: 60.0)
    holes = without(bars, 300, 301, 302)
    by_k = {(T - b.open_ms) // HOUR_MS: b.net_base or 0.0 for b in holes}
    base = []
    for shift in range(1, MONTH_H - 24 + 1):
        present = [by_k[k] for k in range(shift + 1, shift + 25) if k in by_k]
        if len(present) >= 0.9 * 24:
            base.append(math.fsum(present))
    assert len(base) < MONTH_H - 24
    current = math.fsum(by_k[k] for k in range(1, 25))
    expected = (current - statistics.fmean(base)) / statistics.pstdev(base)
    got = value(run("F_zspot_24h", reader_of({SPOT: holes})))
    assert got == pytest.approx(expected, rel=1e-9)


def test_net_z_treats_thin_bars_and_missing_flow_as_gaps() -> None:
    bars = hours(MONTH_H, net=noise(6), vol=lambda k: 60.0)
    thin = tuple(
        bar((T - b.open_ms) // HOUR_MS, net=9.0, coverage=0.89) if b.open_ms >= T - 3 * HOUR_MS
        else b for b in bars
    )  # fmt: skip
    assert_missing(run("F_zspot_24h", reader_of({SPOT: thin})), "low_coverage")
    no_flow = tuple(bar(k, net=None if k <= 3 else 1.0 + k % 5) for k in range(MONTH_H, 0, -1))
    assert_missing(run("F_zspot_24h", reader_of({SPOT: no_flow})), "low_coverage")


def test_net_z_reasons_for_absent_short_and_flat_history() -> None:
    assert_missing(run("F_zspot_24h", reader_of()), "no_data")
    # 当前窗口一条都没有，哪怕更早有数据，也是「窗口里没有输入」。
    old = without(hours(MONTH_H, net=noise(7)), *range(1, 25))
    empty = run("F_zspot_24h", reader_of({SPOT: old}))
    assert_missing(empty, "no_data")
    assert (empty.coverage, empty.as_of_ms) == (0.0, None)
    # 需要 20 × 24 个可用基线窗口：恰好够 / 差一个。
    need = 20 * 24
    enough = hours(24 + need, net=noise(8), vol=lambda k: 60.0)
    # 最早的几个窗口缺头，但只要覆盖度够就算可用，所以多出 2 个。
    assert run("F_zspot_24h", reader_of({SPOT: enough})).reason is None
    fewer = run("F_zspot_24h", reader_of({SPOT: enough[3:]}))
    assert_missing(fewer, "short_baseline")
    assert (fewer.coverage, fewer.as_of_ms) == (1.0, T)
    for flat in (0.0, 0.1):  # 0.1 的前缀和有舍入误差，也必须认出是常数
        steady = hours(MONTH_H, net=lambda k, flat=flat: flat)  # type: ignore[misc]
        assert_missing(run("F_zspot_24h", reader_of({SPOT: steady})), "zero_dispersion")


def test_net_z_rejects_a_window_longer_than_its_data() -> None:
    with pytest.raises(RulesError, match="window_h"):
        run("F_zspot_24h", reader_of(), window_h=48, base_days=1)


# ---------------------------------------------------------------- flow_net_sum / flow_taker_ratio
def test_net_sum_is_the_plain_total_of_the_window() -> None:
    nets = {1: 3.0, 2: -1.5, 3: 0.25, 4: 2.0, 5: 99.0}
    bars = hours(5, net=lambda k: nets[k], vol=lambda k: 200.0)
    result = run("F_zspot_4h", reader_of({SPOT: bars}))
    assert result == RawResult.ok(3.75, coverage=1.0, as_of_ms=T)


def test_net_sum_needs_the_whole_four_hours() -> None:
    bars = hours(8, net=lambda k: 1.0)
    for lost in (1, 4):
        result = run("F_zspot_4h", reader_of({SPOT: without(bars, lost)}))
        assert_missing(result, "low_coverage")
        assert result.coverage == 0.75
    assert_missing(run("F_zspot_4h", reader_of({PERP: bars})), "no_data")


def test_taker_ratio_uses_perp_buys_over_total() -> None:
    nets = {1: 2.0, 2: -4.0, 3: 0.0, 4: 6.0}  # 量各 10：买 6 + 3 + 5 + 8 = 22，合计 40
    bars = hours(4, net=lambda k: nets[k])
    result = run("F_taker_ratio_4h", reader_of({PERP: bars}))
    assert result == RawResult.ok(22 / 40, coverage=1.0, as_of_ms=T)


def test_taker_ratio_missing_cases() -> None:
    assert_missing(run("F_taker_ratio_4h", reader_of()), "no_data")
    three = without(hours(4), 2)
    assert_missing(run("F_taker_ratio_4h", reader_of({PERP: three})), "low_coverage")
    silent = hours(4, vol=lambda k: 0.0)
    assert_missing(run("F_taker_ratio_4h", reader_of({PERP: silent})), "zero_dispersion")
    one_sided = tuple(bar(k, net=None) for k in range(4, 0, -1))
    assert_missing(run("F_taker_ratio_4h", reader_of({PERP: one_sided})), "low_coverage")


# ---------------------------------------------------------------- flow_cb_premium
def quarter(prices: dict[int, float], **extra: float) -> tuple[Bar, ...]:
    """`{第几根: 收盘价}` → 15m 条（Coinbase 没有买卖量）。"""
    return tuple(
        bar(k, net=None, close=px, tf="15m", **extra)  # type: ignore[arg-type]
        for k, px in sorted(prices.items(), reverse=True)
    )


def test_cb_premium_is_the_median_of_aligned_pairs() -> None:
    ref = quarter({5: 100.0, 4: 100.0, 3: 200.0, 2: 100.0, 1: 100.0})
    own = quarter({5: 500.0, 4: 100.1, 3: 200.8, 2: 99.9, 1: 100.3})  # 0.1、0.4、−0.1、0.3 %
    result = run("F_cb_premium", reader_of({CB: own, BN: ref}))
    assert value(result) == pytest.approx(0.2, abs=1e-9)
    assert (result.coverage, result.as_of_ms) == (1.0, T)


def test_cb_premium_never_pairs_different_minutes() -> None:
    ref = quarter({4: 100.0, 3: 100.0, 2: 100.0, 1: 100.0})
    late = run("F_cb_premium", reader_of({CB: quarter({5: 101.0, 4: 101.0, 3: 101.0, 2: 101.0}),
                                          BN: ref}))  # fmt: skip
    assert_missing(late, "low_coverage")
    assert (late.coverage, late.as_of_ms) == (0.75, T)
    apart = run("F_cb_premium", reader_of({CB: quarter({4: 1.0, 2: 1.0}),
                                           BN: quarter({3: 1.0, 1: 1.0})}))  # fmt: skip
    assert_missing(apart, "low_coverage")
    assert apart.coverage == 0.0


def test_cb_premium_missing_side_thin_or_broken_bars() -> None:
    full = quarter({4: 100.0, 3: 100.0, 2: 100.0, 1: 100.0})
    assert_missing(run("F_cb_premium", reader_of()), "no_data")
    assert_missing(run("F_cb_premium", reader_of({BN: full})), "no_data")
    assert_missing(run("F_cb_premium", reader_of({CB: full})), "no_data")
    thin = quarter({4: 100.0, 3: 100.0, 2: 100.0, 1: 100.0}, coverage=0.5)
    assert_missing(run("F_cb_premium", reader_of({CB: thin, BN: full})), "low_coverage")
    broken = quarter({4: 100.0, 3: 100.0, 2: 100.0, 1: 0.0})  # 价格为 0 是坏数据，不许除以它
    assert_missing(run("F_cb_premium", reader_of({CB: full, BN: broken})), "low_coverage")


@pytest.mark.parametrize("bad", [{"tf": "7m"}, {"window_min": 40}, {"window_min": 0}])
def test_cb_premium_rejects_a_bad_rule_file(bad: dict[str, object]) -> None:
    with pytest.raises(RulesError):
        run("F_cb_premium", reader_of(), T, **bad)


# ---------------------------------------------------------------- flow_cvd_price_gap
def walk(count: int, seed: int) -> tuple[Bar, ...]:
    """净买量与价格各自随机、开盘接上一根收盘的 1h 条。"""
    step, net = noise(seed, scale=0.004), noise(seed + 1)
    price, out = 100.0, []
    for k in range(count, 0, -1):
        close = price * math.exp(step(k))
        out.append(bar(k, net=net(k), vol=60.0, open_=price, close=close))
        price = close
    return tuple(out)


def test_cvd_price_gap_is_the_difference_of_two_z_scores() -> None:
    bars = walk(MONTH_H, 21)
    by_open = {b.open_ms: b for b in bars}

    def ret(end_ms: int) -> float:
        first, last = by_open[end_ms - 24 * HOUR_MS], by_open[end_ms - HOUR_MS]
        return math.log(last.close / first.open)

    base = [ret(T - k * HOUR_MS) for k in range(1, MONTH_H - 24 + 1)]
    z_ret = (ret(T) - statistics.fmean(base)) / statistics.pstdev(base)
    result = run("F_cvd_px_gap", reader_of({PERP: bars}))
    assert value(result) == pytest.approx(naive_z(bars, 24, 30) - z_ret, rel=1e-9)
    assert (result.coverage, result.as_of_ms) == (1.0, T)


def test_cvd_price_gap_needs_both_ends_of_the_window() -> None:
    bars = walk(MONTH_H, 23)
    last = run("F_cvd_px_gap", reader_of({PERP: without(bars, 1)}))
    assert_missing(last, "stale_input")
    assert last.as_of_ms == T - HOUR_MS
    assert_missing(run("F_cvd_px_gap", reader_of({PERP: without(bars, 24)})), "low_coverage")
    middle = run("F_cvd_px_gap", reader_of({PERP: without(bars, 12)}))
    assert middle.reason is None
    assert middle.coverage == pytest.approx(23 / 24)


def test_cvd_price_gap_missing_cases() -> None:
    assert_missing(run("F_cvd_px_gap", reader_of()), "no_data")
    bars = walk(MONTH_H, 25)
    assert_missing(run("F_cvd_px_gap", reader_of({PERP: without(bars, 3, 4, 5)})), "low_coverage")
    assert_missing(run("F_cvd_px_gap", reader_of({PERP: bars[-200:]})), "short_baseline")
    still = hours(MONTH_H, net=noise(26), vol=lambda k: 60.0)  # 价格纹丝不动
    assert_missing(run("F_cvd_px_gap", reader_of({PERP: still})), "zero_dispersion")
    broken = (*bars[:-1], bar(1, net=1.0, open_=100.0, close=0.0))
    assert_missing(run("F_cvd_px_gap", reader_of({PERP: broken})), "stale_input")


# ---------------------------------------------------------------- flow_spot_share
def test_spot_share_counts_only_hours_present_on_both_sides() -> None:
    spot = hours(25, vol=lambda k: 1_000.0 if k in (5, 25) else 2.0)
    perp = without(hours(25, vol=lambda k: 6.0), 5)  # 第 5 小时永续缺条：现货那格也不算
    result = run("F_spot_share_24h", reader_of({SPOT: spot, PERP: perp}))
    assert value(result) == pytest.approx(0.25)
    assert result.coverage == pytest.approx(23 / 24)
    assert result.as_of_ms == T


def _share(spot: Sequence[Bar], perp: Sequence[Bar]) -> RawResult:
    reader: FakeReader = reader_of({SPOT: spot, PERP: perp})
    return run("F_spot_share_24h", reader)


def test_spot_share_missing_cases() -> None:
    full = hours(24)
    assert_missing(_share((), ()), "no_data")
    assert_missing(_share(full, ()), "no_data")
    assert_missing(_share((), full), "no_data")
    gone = _share(without(full, 1, 2), without(full, 3))
    assert_missing(gone, "low_coverage")
    assert gone.coverage == pytest.approx(21 / 24)
    assert gone.as_of_ms == T
    silent = hours(24, vol=lambda k: 0.0)
    assert_missing(_share(silent, silent), "zero_dispersion")
