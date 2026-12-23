"""calc/wave.build_boosters：六个助推因子的口径、基线不足的处理、只用已收盘数据。"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence

import pytest

from contract import BOOSTER_IDS, Booster
from market.calc import wave as wave_calc
from market.calc.types_p2 import BoosterInputs
from market.domain import DvolPoint, MarketKind, Venue
from market.domain_p2 import BarAgg
from market.rules.p2 import load_structure_rules

from .box_helpers import T0, H, lcg, with_section

RULES = load_structure_rules()
CFG = RULES.wave.boosters
D = 24 * H
NOW = T0 + 40 * D  # 整点
HOURS = 32 * 24  # 输入覆盖近 32 天（取数范围是 31 天，多给一天余量）


def hour_bar(
    hours_ago: int, *, net: float | None = 0.0, vol: float = 10.0, venue: Venue = "binance",
    market: MarketKind = "perp", end_ms: int = NOW,
) -> BarAgg:  # fmt: skip
    """收盘时刻在 `end_ms` 之前 `hours_ago − 1` 小时的那根 1H 条（`hours_ago=1` 即最近一根）。"""
    buy = None if net is None else (vol + net) / 2
    sell = None if net is None else (vol - net) / 2
    return BarAgg(venue, market, "BTC", "1h", end_ms - hours_ago * H, 100.0, 101.0, 99.0, 100.0,
                  vol, buy, sell, 60)  # fmt: skip


def series(
    net: Callable[[int], float | None],
    *,
    hours: int = HOURS,
    vol: Callable[[int], float] | None = None,
    venue: Venue = "binance",
    market: MarketKind = "perp",
    end_ms: int = NOW,
) -> tuple[BarAgg, ...]:
    """近 `hours` 小时的 1H 条，升序；`net(k)` / `vol(k)` 的 k 是「距今第几小时」（1 为最近）。"""
    return tuple(
        hour_bar(
            k,
            net=net(k),
            vol=10.0 if vol is None else vol(k),
            venue=venue,
            market=market,
            end_ms=end_ms,
        )
        for k in range(hours, 0, -1)
    )


def noisy(seed: int, bias_recent: float = 0.0) -> Callable[[int], float]:
    rnd = lcg(seed)
    values = [(next(rnd) - 0.5) * 8.0 for _ in range(HOURS + 1)]
    return lambda k: values[k] + (bias_recent if k <= 24 else 0.0)


def inputs(
    perp: Sequence[BarAgg] = (), spot: Sequence[BarAgg] = (),
    volume: Mapping[str, Sequence[BarAgg]] | None = None, dvol: DvolPoint | None = None,
    history: Sequence[DvolPoint] = (),
) -> BoosterInputs:  # fmt: skip
    return BoosterInputs(perp, spot, volume or {}, dvol, history)


def build(data: BoosterInputs, now_ms: int = NOW) -> dict[str, Booster]:
    out = wave_calc.build_boosters(data, now_ms, RULES)
    assert tuple(b.id for b in out) == BOOSTER_IDS
    assert [b.label for b in out] == [CFG.labels[i] for i in BOOSTER_IDS]
    return {b.id: b for b in out}


def naive_z(bars: Sequence[BarAgg], hours: int, end_ms: int = NOW, base_days: int = 30) -> float:
    """对照实现：逐个窗口直接求和，再算当前窗口相对基线窗口的 z（总体标准差）。"""

    def total(window_end: int) -> float:
        return math.fsum(
            b.net_base or 0.0 for b in bars if window_end - hours * H <= b.open_ms < window_end
        )

    base = [total(end_ms - k * H) for k in range(1, (base_days + 1) * 24 - hours + 1)]
    mean = math.fsum(base) / len(base)
    std = math.sqrt(math.fsum((x - mean) ** 2 for x in base) / len(base))
    return (total(end_ms) - mean) / std


# ---------------------------------------------------------------- 全空 / 固定项
def test_everything_is_unavailable_without_data() -> None:
    out = build(inputs())
    assert all(not b.available and b.value is None for b in out.values())
    for booster_id in BOOSTER_IDS[:-1]:
        assert out[booster_id].reading == CFG.accumulating
    assert out["E_btc_qqq"].reading == CFG.unavailable["E_btc_qqq"]


def test_ids_listed_as_unavailable_in_rules_are_never_computed() -> None:
    off = dict(CFG.unavailable) | {"F_zperp_24h": "停用：口径复核中"}
    rules = with_section(RULES, "wave", boosters=CFG.model_copy(update={"unavailable": off}))
    perp = series(noisy(3, 2.0))
    out = {b.id: b for b in wave_calc.build_boosters(inputs(perp), NOW, rules)}
    assert (out["F_zperp_24h"].available, out["F_zperp_24h"].reading) == (False, "停用：口径复核中")
    assert out["F_zperp_7d"].available is True


# ---------------------------------------------------------------- 永续 / 现货净买的 z
def test_perp_z_matches_a_brute_force_reference() -> None:
    perp = series(noisy(11, 1.5))
    out = build(inputs(perp))
    assert out["F_zperp_24h"].value == pytest.approx(naive_z(perp, 24), rel=1e-9)
    assert out["F_zperp_7d"].value == pytest.approx(naive_z(perp, 168), rel=1e-9)
    assert out["F_zperp_24h"].available is True
    assert out["F_zperp_24h"].value is not None
    assert out["F_zperp_24h"].value > 2  # 最近 24 小时每小时多买 1.5：明显高于常态
    assert "高于" in out["F_zperp_24h"].reading
    assert "30 日" in out["F_zperp_24h"].reading


def test_negative_z_reads_as_below_normal() -> None:
    out = build(inputs(series(noisy(11, -1.5))))
    assert out["F_zperp_24h"].value is not None
    assert out["F_zperp_24h"].value < -2
    assert "低于" in out["F_zperp_24h"].reading


def test_z_ignores_scale_and_offset_of_the_whole_series() -> None:
    base = noisy(5, 0.7)
    plain = build(inputs(series(base)))
    moved = build(inputs(series(lambda k: 3.0 * (base(k) or 0.0) + 2.0)))
    for booster_id in ("F_zperp_24h", "F_zperp_7d"):
        assert moved[booster_id].value == pytest.approx(plain[booster_id].value, rel=1e-9)


def test_spot_minus_perp() -> None:
    perp = series(noisy(11, 1.5))
    spot = series(noisy(12, -0.5), market="spot")
    out = build(inputs(perp, spot))
    expected = naive_z(spot, 24) - naive_z(perp, 24)
    assert out["F_spot_perp24"].value == pytest.approx(expected, rel=1e-9)
    assert "弱于" in out["F_spot_perp24"].reading
    flipped = build(inputs(spot, perp))  # 两边对调：现货更强
    assert flipped["F_spot_perp24"].value == pytest.approx(-expected, rel=1e-9)
    assert "强于" in flipped["F_spot_perp24"].reading


def test_spot_minus_perp_needs_both_sides() -> None:
    perp = series(noisy(11))
    no_flow = series(lambda k: None, market="spot")
    out = build(inputs(perp, no_flow))
    assert out["F_zperp_24h"].available is True
    assert (out["F_spot_perp24"].available, out["F_spot_perp24"].reading) == (
        False,
        CFG.accumulating,
    )


def test_flat_baseline_has_no_z() -> None:
    out = build(inputs(series(lambda k: 1.0)))  # 每个窗口都一样：标准差为 0
    assert out["F_zperp_24h"].available is False
    assert out["F_zperp_7d"].available is False


@pytest.mark.parametrize(
    ("days", "day_ok", "week_ok"),
    [(20, False, False), (21, True, False), (26, True, False), (27, True, True)],
)
def test_z_needs_twenty_days_of_baseline_windows(days: int, day_ok: bool, week_ok: bool) -> None:
    # 基线窗口至少 480 个：24h 窗口要有约 21 天的数据，7d 窗口要有约 27 天
    perp = series(noisy(11), hours=days * 24)
    out = build(inputs(perp))
    assert out["F_zperp_24h"].available is day_ok
    assert out["F_zperp_7d"].available is week_ok


@pytest.mark.parametrize(("missing", "available"), [(2, True), (3, False)])
def test_current_window_tolerates_only_small_gaps(missing: int, available: bool) -> None:
    # 聚合覆盖度下限 0.9：24 小时窗口至少要有 22 根带买卖量的条
    base = noisy(11)
    holes = set(range(5, 5 + missing))
    perp = series(lambda k: None if k in holes else base(k))
    out = build(inputs(perp))
    assert out["F_zperp_24h"].available is available
    if available:
        kept = tuple(b for b in perp if b.net_base is not None)
        assert out["F_zperp_24h"].value == pytest.approx(naive_z(kept, 24), rel=1e-9)


def test_bars_missing_altogether_count_like_bars_without_flow() -> None:
    base = noisy(11)
    perp = tuple(b for b in series(base) if not NOW - 8 * H <= b.open_ms < NOW - 5 * H)
    assert build(inputs(perp))["F_zperp_24h"].available is False


# ---------------------------------------------------------------- 只用已收盘的数据
def test_bars_not_closed_by_now_are_ignored() -> None:
    perp = series(noisy(11, 1.0))
    future = tuple(hour_bar(-k, net=500.0) for k in range(0, 5))  # 收盘时刻都在 NOW 之后
    assert build(inputs((*perp, *future))) == build(inputs(perp))
    # 时刻往前拨半小时：最后一根（刚好在 NOW 收盘）还没收盘，窗口整体后退一小时
    earlier = build(inputs(perp), NOW - 30 * 60_000)
    assert earlier == build(inputs(perp[:-1]), NOW - 30 * 60_000)
    assert earlier["F_zperp_24h"].value == pytest.approx(
        naive_z(perp[:-1], 24, end_ms=NOW - H), rel=1e-9
    )


def test_one_bar_of_lag_is_fine_but_stale_data_is_not() -> None:
    perp = series(noisy(11, 1.0))
    lagging = build(inputs(perp), NOW + 59 * 60_000)  # 下一根还没聚合出来
    assert lagging["F_zperp_24h"].value == pytest.approx(naive_z(perp, 24), rel=1e-9)
    one_behind = build(inputs(perp), NOW + H + 59 * 60_000)  # 水位落后一根：仍可用
    assert one_behind["F_zperp_24h"].available is True
    stale = build(inputs(perp), NOW + 2 * H)  # 落后两根：不拿旧窗口冒充
    assert stale["F_zperp_24h"].available is False
    assert stale["F_zperp_7d"].available is False


def test_bars_of_another_timeframe_are_rejected() -> None:
    wrong = BarAgg(
        "binance", "perp", "BTC", "4h", NOW - 4 * H, 1.0, 2.0, 0.5, 1.5, 9.0, 5.0, 4.0, 240
    )
    with pytest.raises(ValueError, match="1h"):
        wave_calc.build_boosters(inputs((wrong,)), NOW, RULES)


# ---------------------------------------------------------------- DVOL 分位
def daily(values: Sequence[float], *, end_ms: int = NOW) -> tuple[DvolPoint, ...]:
    """每天一个点（当天 12:00），升序，最后一个是 `end_ms` 所在日的前一天。"""
    count = len(values)
    return tuple(
        DvolPoint("BTC", end_ms - (count - i) * D + 12 * H, v) for i, v in enumerate(values)
    )


@pytest.mark.parametrize(
    ("current", "pct"), [(150.5, 75.0), (150.0, 74.75), (0.5, 0.0), (999.0, 100.0)]
)
def test_dvol_percentile(current: float, pct: float) -> None:
    history = daily([float(i) for i in range(1, 201)])
    out = build(inputs(dvol=DvolPoint("BTC", NOW - 60_000, current), history=history))
    assert out["O_dvol_pct"].value == pct
    assert out["O_dvol_pct"].available is True
    assert f"{current:.1f}" in out["O_dvol_pct"].reading


@pytest.mark.parametrize(("days", "available"), [(179, False), (180, True)])
def test_dvol_needs_enough_daily_points(days: int, available: bool) -> None:
    history = daily([50.0 + i % 7 for i in range(days)])
    out = build(inputs(dvol=DvolPoint("BTC", NOW - 60_000, 52.0), history=history))
    assert out["O_dvol_pct"].available is available
    if not available:
        assert out["O_dvol_pct"].reading == CFG.accumulating


def test_dvol_uses_one_close_per_day_within_the_lookback() -> None:
    base = daily([float(i) for i in range(1, 201)])
    # 同一天里更早的点、一年以前的点、NOW 之后的点都不该影响结果
    intraday = tuple(DvolPoint("BTC", p.ts_ms - 6 * H, 9_999.0) for p in base)
    ancient = tuple(DvolPoint("BTC", NOW - (400 + i) * D, 9_999.0) for i in range(30, 0, -1))
    future = (DvolPoint("BTC", NOW + D, 9_999.0),)
    history = tuple(sorted((*ancient, *intraday, *base, *future), key=lambda p: p.ts_ms))
    out = build(inputs(dvol=DvolPoint("BTC", NOW - 60_000, 150.5), history=history))
    assert out["O_dvol_pct"].value == 75.0


def test_dvol_missing_or_from_the_future_is_unavailable() -> None:
    history = daily([float(i) for i in range(1, 201)])
    assert build(inputs(history=history))["O_dvol_pct"].available is False
    ahead = DvolPoint("BTC", NOW + 1, 60.0)
    assert build(inputs(dvol=ahead, history=history))["O_dvol_pct"].available is False


# ---------------------------------------------------------------- 三所成交量
def flat_volume(venue: Venue, recent: float, base: float) -> tuple[BarAgg, ...]:
    return series(lambda k: 0.0, vol=lambda k: recent if k <= 24 else base, venue=venue)


def test_volume_ratio_over_three_venues() -> None:
    volume = {
        "binance": flat_volume("binance", 40.0, 10.0),
        "bybit": flat_volume("bybit", 10.0, 6.0),
        "okx": flat_volume("okx", 10.0, 4.0),
    }
    out = build(inputs(volume=volume))
    assert out["V_mkt24h"].value == pytest.approx(3.0)  # (40 + 10 + 10) ÷ (10 + 6 + 4)
    assert "3.00 倍" in out["V_mkt24h"].reading
    assert "仅" not in out["V_mkt24h"].reading


def test_volume_ratio_with_a_venue_missing_says_so() -> None:
    volume = {"binance": flat_volume("binance", 15.0, 10.0), "okx": flat_volume("okx", 15.0, 10.0)}
    out = build(inputs(volume=volume))
    assert out["V_mkt24h"].value == pytest.approx(1.5)
    assert "仅 binance、okx" in out["V_mkt24h"].reading
    stale = dict(volume) | {"bybit": flat_volume("bybit", 99.0, 1.0)[:-5]}  # bybit 水位落后 5 小时
    assert build(inputs(volume=stale))["V_mkt24h"].value == pytest.approx(1.5)
    unknown = dict(volume) | {"coinbase": flat_volume("coinbase", 99.0, 1.0)}  # 不在规则名单里
    assert build(inputs(volume=unknown))["V_mkt24h"].value == pytest.approx(1.5)


def test_volume_hours_need_every_venue() -> None:
    binance = flat_volume("binance", 20.0, 10.0)
    # okx 在基线段缺了 200 个小时：那些小时不进基线；最近 24 小时缺 3 根则整项不可用
    okx_base_gap = tuple(
        b for b in flat_volume("okx", 20.0, 10.0) if not 100 < (NOW - b.open_ms) // H <= 300
    )
    out = build(inputs(volume={"binance": binance, "okx": okx_base_gap}))
    assert out["V_mkt24h"].value == pytest.approx(2.0)
    okx_recent_gap = tuple(
        b for b in flat_volume("okx", 20.0, 10.0) if not 5 < (NOW - b.open_ms) // H <= 8
    )
    out = build(inputs(volume={"binance": binance, "okx": okx_recent_gap}))
    assert (out["V_mkt24h"].available, out["V_mkt24h"].reading) == (False, CFG.accumulating)


@pytest.mark.parametrize(("days", "available"), [(20, False), (21, True)])
def test_volume_needs_the_minimum_baseline_days(days: int, available: bool) -> None:
    bars = series(lambda k: 0.0, hours=days * 24, vol=lambda k: 20.0 if k <= 24 else 10.0)
    out = build(inputs(volume={"binance": bars}))
    assert out["V_mkt24h"].available is available


def test_volume_baseline_excludes_the_current_day_and_zero_baseline_is_unavailable() -> None:
    spike = series(lambda k: 0.0, vol=lambda k: 1_000.0 if k <= 24 else 10.0)
    assert build(inputs(volume={"binance": spike}))["V_mkt24h"].value == pytest.approx(100.0)
    dead = series(lambda k: 0.0, vol=lambda k: 5.0 if k <= 24 else 0.0)
    assert build(inputs(volume={"binance": dead}))["V_mkt24h"].available is False


def test_inputs_are_not_mutated() -> None:
    perp = series(noisy(11))
    data = inputs(
        perp, perp, {"binance": perp}, DvolPoint("BTC", NOW - 1, 50.0), daily([50.0] * 200)
    )
    snapshot = (tuple(data.perp_bars), dict(data.volume_bars), tuple(data.dvol_history))
    build(data)
    assert (tuple(data.perp_bars), dict(data.volume_bars), tuple(data.dvol_history)) == snapshot
