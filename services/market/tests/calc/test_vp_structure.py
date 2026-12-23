"""vp.build_structure_block：UTC 周期切分、覆盖度、三所合成、裸 POC（规格 3.3）。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from market.calc._periods import period_start, recent_periods
from market.calc.types import StructureInputs
from market.calc.vp import build_structure_block
from market.domain import Bar1m, Venue
from market.rules import load_rules
from market.rules.model import VpRules

MIN_MS = 60_000
DAY_MS = 86_400_000


def _ms(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=UTC).timestamp() * 1000)


# 2026-12-19 是周六；本周一 = 12-14，上周一 = 12-07。
NOW = _ms(2026, 12, 19, 10, 30)
TODAY = _ms(2026, 12, 19)


@pytest.fixture(scope="module")
def rules() -> VpRules:
    return load_rules().vp


def _bar(
    open_ms: int, low: float, high: float, vol: float = 1.0, venue: Venue = "binance"
) -> Bar1m:
    return Bar1m(
        venue=venue,
        market="perp",
        symbol="BTC",
        open_ms=open_ms,
        open=low,
        high=high,
        low=low,
        close=high,
        vol_base=vol,
    )


def _minutes(
    start_ms: int,
    end_ms: int,
    price_of: Callable[[int], float],
    *,
    vol: float = 1.0,
    venue: Venue = "binance",
    skip: Callable[[int], bool] | None = None,
) -> list[Bar1m]:
    """`[start_ms, end_ms)` 每分钟一根 low == high 的条。"""
    return [
        _bar(t, price_of(t), price_of(t), vol, venue)
        for t in range(start_ms, end_ms, MIN_MS)
        if skip is None or not skip(t)
    ]


def _day_price(
    base_day_ms: int, prices: dict[int, float], default: float
) -> Callable[[int], float]:
    """按「距 base_day_ms 的天数偏移」取价。"""
    return lambda t: prices.get((t - base_day_ms) // DAY_MS, default)


def test_period_starts_are_utc() -> None:
    ts = _ms(2026, 12, 19, 10, 30)
    assert period_start("day", ts) == _ms(2026, 12, 19)
    assert period_start("week", ts) == _ms(2026, 12, 14)
    assert period_start("month", ts) == _ms(2026, 12, 1)
    # 周一 00:00 整属于新的一周；周日 23:59 属于上一周。
    assert period_start("week", _ms(2026, 12, 14)) == _ms(2026, 12, 14)
    assert period_start("week", _ms(2026, 12, 13, 23, 59)) == _ms(2026, 12, 7)
    assert period_start("month", _ms(2027, 1, 1) - 1) == _ms(2026, 12, 1)


def test_recent_periods_cross_year_and_month_lengths() -> None:
    periods = recent_periods("month", _ms(2027, 1, 15), 3)
    assert [(p.start_ms, p.end_ms) for p in periods] == [
        (_ms(2027, 1, 1), _ms(2027, 2, 1)),
        (_ms(2026, 12, 1), _ms(2027, 1, 1)),
        (_ms(2026, 11, 1), _ms(2026, 12, 1)),
        (_ms(2026, 10, 1), _ms(2026, 11, 1)),
    ]
    weeks = recent_periods("week", NOW, 1)
    assert [(p.start_ms, p.end_ms) for p in weeks] == [
        (_ms(2026, 12, 14), _ms(2026, 12, 21)),
        (_ms(2026, 12, 7), _ms(2026, 12, 14)),
    ]


def test_day_boundary_is_utc_midnight(rules: VpRules) -> None:
    # 昨天全天在 105，今天在 205：23:59 那根归昨天，00:00 那根归今天。
    bars = _minutes(TODAY - DAY_MS, NOW, lambda t: 105.0 if t < TODAY else 205.0)
    block = build_structure_block(
        StructureInputs(price=205.0, bars_by_venue={"binance": bars}), NOW, rules
    )
    day = block.vp.day
    assert day.cur is not None
    assert day.prev is not None
    assert (day.cur.poc, day.cur.val, day.cur.vah) == (200.0, 200.0, 210.0)
    assert day.cur.volume_btc == pytest.approx(630.0)  # 10.5 小时
    assert day.cur.va_rel == "inside"
    assert day.prev.poc == 100.0
    assert day.prev.volume_btc == pytest.approx(1440.0)
    assert day.prev.va_rel == "above"
    assert day.cur.bin_usd == rules.day.bin_usd
    assert block.venues_used == ("binance",)
    # 只有两天数据：本周从周一起不完整 → null，不许用残缺窗口冒充。
    assert block.vp.week.cur is None
    assert block.vp.week.prev is None
    assert block.vp.month.cur is None


def test_unclosed_and_future_bars_are_ignored(rules: VpRules) -> None:
    bars = _minutes(TODAY, NOW + 5 * MIN_MS, lambda t: 205.0 if t < NOW else 905.0, vol=1.0)
    block = build_structure_block(
        StructureInputs(price=None, bars_by_venue={"binance": bars}), NOW, rules
    )
    assert block.vp.day.cur is not None
    assert block.vp.day.cur.poc == 200.0
    assert block.vp.day.cur.volume_btc == pytest.approx(630.0)
    assert block.vp.day.cur.va_rel is None


def test_incomplete_period_is_null(rules: VpRules) -> None:
    # 昨天缺 10% 的条（低于 98% 覆盖度）→ prev 为 null；今天完整 → cur 正常。
    def skip(t: int) -> bool:
        return t < TODAY and (t // MIN_MS) % 10 == 0

    bars = _minutes(TODAY - DAY_MS, NOW, lambda _t: 105.0, skip=skip)
    block = build_structure_block(
        StructureInputs(price=105.0, bars_by_venue={"binance": bars}), NOW, rules
    )
    assert block.vp.day.prev is None
    assert block.vp.day.cur is not None
    assert block.naked_pocs == ()


def test_any_venue_incomplete_nulls_the_period(rules: VpRules) -> None:
    full = _minutes(TODAY - DAY_MS, NOW, lambda _t: 105.0)
    partial = _minutes(TODAY, NOW, lambda _t: 105.0, venue="bybit")
    block = build_structure_block(
        StructureInputs(price=105.0, bars_by_venue={"binance": full, "bybit": partial}), NOW, rules
    )
    assert block.vp.day.cur is not None
    assert block.vp.day.prev is None  # bybit 昨天没有数据


def test_synthetic_volume_sums_venues_in_rule_order(rules: VpRules) -> None:
    by_venue = {
        "okx": _minutes(TODAY, NOW, lambda _t: 105.0, vol=1.0, venue="okx"),
        "binance": _minutes(TODAY, NOW, lambda _t: 205.0, vol=3.0),
        "bybit": _minutes(TODAY, NOW, lambda _t: 105.0, vol=1.5, venue="bybit"),
        "coinbase": _minutes(TODAY, NOW, lambda _t: 905.0, vol=100.0, venue="coinbase"),
        "empty": [],
    }
    block = build_structure_block(StructureInputs(price=None, bars_by_venue=by_venue), NOW, rules)
    assert block.venues_used == ("binance", "bybit", "okx")  # 规则顺序；规则外与空的场所不算
    cur = block.vp.day.cur
    assert cur is not None
    assert cur.volume_btc == pytest.approx(630 * 5.5)
    assert cur.poc == 200.0  # 币安 3.0 > bybit + okx 2.5


def test_no_data_gives_all_null(rules: VpRules) -> None:
    block = build_structure_block(StructureInputs(price=100.0, bars_by_venue={}), NOW, rules)
    for pair in (block.vp.month, block.vp.week, block.vp.day):
        assert pair.cur is None
        assert pair.prev is None
    assert block.naked_pocs == ()
    assert block.venues_used == ()


def test_naked_poc_removed_once_touched(rules: VpRules) -> None:
    # D-3 在 105、D-2 在 205、D-1 在 305、今天在 405。
    # D-1 的 POC 档 [300,310)：今天的条都在 405 → 裸；D-2(200)、D-3(100) 之后没再回去 → 裸。
    prices = {-3: 105.0, -2: 205.0, -1: 305.0, 0: 405.0}
    bars = _minutes(TODAY - 3 * DAY_MS, NOW, _day_price(TODAY, prices, 405.0))
    block = build_structure_block(
        StructureInputs(price=305.0, bars_by_venue={"binance": bars}), NOW, rules
    )
    naked = [(n.period, n.period_start_ms, n.price, n.age_periods) for n in block.naked_pocs]
    assert naked == [
        ("day", TODAY - DAY_MS, 300.0, 1),
        ("day", TODAY - 2 * DAY_MS, 200.0, 2),
        ("day", TODAY - 3 * DAY_MS, 100.0, 3),
    ]

    # 今天最后一根换成 [195, 310]：触及 300 与 200 → 两个都移除，100 仍裸。
    spike = _bar(NOW - MIN_MS, 195.0, 310.0, 0.0)
    replaced = [b for b in bars if b.open_ms != NOW - MIN_MS] + [spike]
    block2 = build_structure_block(
        StructureInputs(price=305.0, bars_by_venue={"binance": replaced}), NOW, rules
    )
    assert [(n.price, n.age_periods) for n in block2.naked_pocs] == [(100.0, 3)]


@pytest.mark.parametrize(
    ("low", "high", "touched"),
    [
        (100_005.0, 100_009.0, True),  # 完全落在 POC 档 [100000, 100010) 内部，没打到下沿
        (100_009.9, 100_050.0, True),  # 从上方回到档内
        (100_010.0, 100_050.0, False),  # 只碰到档上沿（开区间）
        (99_950.0, 99_999.9, False),  # 在档下方
        (99_950.0, 100_000.0, True),  # 从下方碰到档下沿
    ],
)
def test_naked_poc_touch_is_judged_against_the_whole_poc_bin(
    rules: VpRules, low: float, high: float, touched: bool
) -> None:
    """M-4：POC 是一个价格档 [poc, poc + bin_usd)，价格回到档内任何位置都算触及。"""
    yesterday = _minutes(TODAY - DAY_MS, TODAY, lambda _t: 100_005.0)
    today = _minutes(TODAY, NOW - MIN_MS, lambda _t: 100_305.0)
    probe = _bar(NOW - MIN_MS, low, high, 0.0)
    block = build_structure_block(
        StructureInputs(price=None, bars_by_venue={"binance": [*yesterday, *today, probe]}),
        NOW,
        rules,
    )
    assert [n.price for n in block.naked_pocs] == ([] if touched else [100_000.0])


def test_touch_by_any_participating_venue_counts(rules: VpRules) -> None:
    prices = {-1: 105.0, 0: 305.0}
    binance = _minutes(TODAY - DAY_MS, NOW, _day_price(TODAY, prices, 305.0))
    bybit = _minutes(TODAY - DAY_MS, NOW, _day_price(TODAY, prices, 305.0), venue="bybit")
    block = build_structure_block(
        StructureInputs(price=None, bars_by_venue={"binance": binance, "bybit": bybit}), NOW, rules
    )
    assert [n.price for n in block.naked_pocs] == [100.0]
    wick = _bar(NOW - MIN_MS, 95.0, 305.0, 1.0, "bybit")
    bybit2 = [b for b in bybit if b.open_ms != NOW - MIN_MS] + [wick]
    block2 = build_structure_block(
        StructureInputs(price=None, bars_by_venue={"binance": binance, "bybit": bybit2}), NOW, rules
    )
    assert block2.naked_pocs == ()


def test_naked_poc_touch_needs_a_bar_covering_it_not_just_a_gap(rules: VpRules) -> None:
    # D-2 在 205，D-1 在 105，今天在 305：价格「跳过」了 200，但没有任何一根条覆盖它 → 仍裸。
    prices = {-2: 205.0, -1: 105.0, 0: 305.0}
    bars = _minutes(TODAY - 2 * DAY_MS, NOW, _day_price(TODAY, prices, 305.0))
    block = build_structure_block(
        StructureInputs(price=305.0, bars_by_venue={"binance": bars}), NOW, rules
    )
    assert [(n.price, n.age_periods) for n in block.naked_pocs] == [(100.0, 1), (200.0, 2)]


def test_naked_poc_lookback_and_ordering(rules: VpRules) -> None:
    # 80 天数据，每天一个不重复的价位：日线只回看 30 个、周线 12 个、月线 6 个。
    start = TODAY - 80 * DAY_MS
    bars = _minutes(start, NOW, lambda t: 10_000.0 + 1_000.0 * ((t - start) // DAY_MS) + 5.0)
    block = build_structure_block(
        StructureInputs(price=None, bars_by_venue={"binance": bars}), NOW, rules
    )
    by_period: dict[str, list[int]] = {"month": [], "week": [], "day": []}
    for n in block.naked_pocs:
        by_period[n.period].append(n.age_periods)
    assert [n.period for n in block.naked_pocs] == sorted(
        (n.period for n in block.naked_pocs), key=["month", "week", "day"].index
    )
    assert by_period["day"] == list(range(1, rules.day.naked_lookback + 1))
    # 80 天前 = 09-30：10、11 月完整（age 2、1）；周线从 10-05 那周起完整，共 10 个完整周。
    assert by_period["month"] == [1, 2]
    assert by_period["week"] == list(range(1, 11))
    starts = {n.period: n.period_start_ms for n in block.naked_pocs if n.age_periods == 1}
    assert starts == {"month": _ms(2026, 11, 1), "week": _ms(2026, 12, 7), "day": _ms(2026, 12, 18)}
    assert block.vp.month.prev is not None
    assert block.vp.week.prev is not None
    assert block.vp.month.cur is not None
    assert block.vp.month.cur.bin_usd == rules.month.bin_usd
    assert block.vp.week.cur is not None
    assert block.vp.week.cur.bin_usd == rules.week.bin_usd


def test_inputs_are_not_mutated(rules: VpRules) -> None:
    bars = _minutes(TODAY, NOW, lambda _t: 105.0)
    snapshot = list(bars)
    build_structure_block(StructureInputs(price=None, bars_by_venue={"binance": bars}), NOW, rules)
    assert bars == snapshot
