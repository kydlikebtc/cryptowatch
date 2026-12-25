"""拐点确认那一刻的盘面（P6 规格 1.2）：七项各自的窗口、分母与缺失条件，以及不看确认之后的数据。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

import pytest

from contract import PivotContext
from market.calc.pivot_context import ContextInputs, pivot_context
from market.domain import FlowHour, FundingSnap, OiSnap, Venue
from market.domain_p2 import BarAgg, LiqBucket
from market.rules.p2 import load_structure_rules

RULES = load_structure_rules()
MIN = 60_000
H = 60 * MIN
H4 = 4 * H
DAY = 24 * H
END = 1_797_552_000_000  # 2026-12-18 00:00 UTC：4H / 日线边界
START = END - 3 * H4  # 极值那根开盘；窗口 12 小时
MINUTES = (END - START) // MIN
VENUES: tuple[Venue, ...] = ("binance", "bybit", "okx")


def bar(back: int, vol: float = 10.0) -> BarAgg:
    """确认那根往前数第 `back` 根 4H 条（0 就是确认那根）。"""
    open_ms = END - (back + 1) * H4
    return BarAgg("binance", "perp", "BTC", "4h", open_ms, 1.0, 1.0, 1.0, 1.0, vol, minutes=240)


def bars(count: int = 31, *, last_vol: float = 25.0) -> tuple[BarAgg, ...]:
    return (*(bar(i) for i in range(count - 1, 0, -1)), bar(0, last_vol))


def flow(net_per_h: float, minutes: int = 60) -> tuple[FlowHour, ...]:
    return tuple(FlowHour(ms, 100.0 + net_per_h, 100.0, minutes) for ms in range(START, END, H))


def oi_pair(before: float, after: float, venue: Venue) -> tuple[OiSnap, ...]:
    return tuple(
        OiSnap(venue, "BTC", ts, value, 0.0)
        for ts, value in ((START - 3 * MIN, before), (END - MIN, after))
    )


def liq(
    venue: Venue, *, count: int = MINUTES, complete: int | None = None, long_usd: float = 1000.0
) -> tuple[LiqBucket, ...]:
    good = count if complete is None else complete
    return tuple(
        LiqBucket(venue, "BTC", START + i * MIN, long_usd, 500.0, 1, i < good, True)
        for i in range(count)
    )


def funding(rates: Sequence[float]) -> tuple[FundingSnap, ...]:
    """每小时一点，最后一点就在确认时刻。"""
    first = END - (len(rates) - 1) * H
    return tuple(
        FundingSnap("binance", "BTC", first + i * H, rate, 8.0) for i, rate in enumerate(rates)
    )


FULL = ContextInputs(
    start_ms=START, end_ms=END, bars=bars(), perp=flow(2.0), spot=flow(-1.5),
    oi={venue: oi_pair(100.0, 104.0, venue) for venue in VENUES},
    liq=(*liq("binance"), *liq("bybit")),
    funding=funding([i / 1000 for i in range(720)]),
)  # fmt: skip
EMPTY = ContextInputs(START, END, (), (), (), {}, (), ())


def ctx(inputs: ContextInputs) -> PivotContext:
    found = pivot_context(inputs, RULES)
    assert found is not None
    return found


def test_every_field_from_a_complete_window() -> None:
    assert ctx(FULL) == PivotContext(
        vol_x=2.5,  # 25 ÷ 10
        perp_net_btc=24.0,  # 12 小时 × 2
        spot_net_btc=-18.0,
        oi_chg_pct=4.0,
        liq_long_usd_m=1.44,  # 两所 × 720 分钟 × 1000
        liq_short_usd_m=0.72,
        funding_pctile=99.93,  # 720 点里最高：（719 + 半个）÷ 720
    )


def test_nothing_known_is_no_context_at_all() -> None:
    assert pivot_context(EMPTY, RULES) is None


@pytest.mark.parametrize(
    ("inputs", "field"),
    [
        (replace(EMPTY, bars=FULL.bars), "vol_x"),
        (replace(EMPTY, perp=FULL.perp), "perp_net_btc"),
        (replace(EMPTY, spot=FULL.spot), "spot_net_btc"),
        (replace(EMPTY, oi=FULL.oi), "oi_chg_pct"),
        (replace(EMPTY, liq=FULL.liq), "liq_long_usd_m"),
        (replace(EMPTY, funding=FULL.funding), "funding_pctile"),
    ],
)
def test_each_input_only_feeds_its_own_field(inputs: ContextInputs, field: str) -> None:
    """缺一类数据只空一项，不牵连别的。"""
    found = ctx(inputs).model_dump()
    with_value = {name for name, value in found.items() if value is not None}
    expected = {"liq_long_usd_m", "liq_short_usd_m"} if field.startswith("liq") else {field}
    assert with_value == expected


# ---------------------------------------------------------------- 量能
def test_volume_needs_thirty_bars_before_the_confirming_one() -> None:
    assert ctx(replace(FULL, bars=bars(31))).vol_x == 2.5
    assert ctx(replace(FULL, bars=bars(30))).vol_x is None  # 只有 29 根可比
    assert ctx(replace(FULL, bars=bars(60))).vol_x == 2.5  # 更早的不算


def test_volume_needs_the_confirming_bar_itself() -> None:
    assert ctx(replace(FULL, bars=bars(40)[:-1])).vol_x is None


def test_volume_tolerates_a_few_missing_bars_but_not_a_long_hole() -> None:
    history = bars(60)
    few = (*history[:40], *history[43:])  # 缺 3 根：30 根落在 33 个周期里
    many = (*history[:40], *history[44:])  # 缺 4 根：34 个周期，缺口超过一成
    assert ctx(replace(FULL, bars=few)).vol_x == 2.5
    assert ctx(replace(FULL, bars=many)).vol_x is None


def test_zero_average_volume_has_no_multiple() -> None:
    silent = (*(replace(b, vol_base=0.0) for b in bars()[:-1]), bar(0))
    assert ctx(replace(FULL, bars=silent)).vol_x is None


# ---------------------------------------------------------------- 主动净买入
def test_net_flow_needs_enough_minutes_with_flow() -> None:
    """有买卖量的分钟占比低于规则下限（0.9）为空；刚好在线上就给。"""
    assert ctx(replace(FULL, perp=flow(2.0, minutes=54))).perp_net_btc == 24.0  # 恰好 90%
    short = (*flow(2.0, minutes=54)[:-1], replace(flow(2.0)[-1], minutes=53))
    assert ctx(replace(FULL, perp=short)).perp_net_btc is None
    assert ctx(replace(FULL, spot=flow(1.0)[:10])).spot_net_btc is None  # 12 小时缺 2 小时


# ---------------------------------------------------------------- 持仓量
def test_open_interest_uses_the_same_venues_on_both_ends() -> None:
    lopsided = {**FULL.oi, "okx": oi_pair(100.0, 200.0, "okx")[1:]}  # 起点没有
    assert ctx(replace(FULL, oi=lopsided)).oi_chg_pct is None
    missing: dict[Venue, Sequence[OiSnap]] = {v: r for v, r in FULL.oi.items() if v != "bybit"}
    assert ctx(replace(FULL, oi=missing)).oi_chg_pct is None


def test_open_interest_takes_the_latest_reading_not_after_each_end() -> None:
    late = {
        venue: (*rows, OiSnap(venue, "BTC", END + MIN, 900.0, 0.0))
        for venue, rows in FULL.oi.items()
    }
    assert ctx(replace(FULL, oi=late)).oi_chg_pct == 4.0
    tol = int(RULES.traps.oi_tolerance_min * MIN)

    def shifted(back_ms: int) -> ContextInputs:
        rows = tuple(
            replace(s, ts_ms=START - back_ms) if s.ts_ms < START else s for s in FULL.oi["okx"]
        )
        return replace(FULL, oi={**FULL.oi, "okx": rows})

    assert ctx(shifted(tol)).oi_chg_pct == 4.0
    assert ctx(shifted(tol + 1)).oi_chg_pct is None


def test_open_interest_from_zero_has_no_percentage() -> None:
    zero = {venue: oi_pair(0.0, 10.0, venue) for venue in VENUES}
    assert ctx(replace(FULL, oi=zero)).oi_chg_pct is None


# ---------------------------------------------------------------- 强平
def test_liquidations_need_both_venues_covered() -> None:
    only_one = ctx(replace(FULL, liq=liq("binance")))
    assert (only_one.liq_long_usd_m, only_one.liq_short_usd_m) == (None, None)
    at_line = (*liq("binance", complete=648), *liq("bybit"))  # 恰好 90% 完整
    assert ctx(replace(FULL, liq=at_line)).liq_long_usd_m == 1.44  # 不完整的分钟金额照计
    below = (*liq("binance", complete=647), *liq("bybit"))
    assert ctx(replace(FULL, liq=below)).liq_long_usd_m is None


def test_quiet_window_is_zero_not_missing() -> None:
    quiet = tuple(replace(b, long_usd=0.0, short_usd=0.0) for b in FULL.liq)
    found = ctx(replace(FULL, liq=quiet))
    assert (found.liq_long_usd_m, found.liq_short_usd_m) == (0.0, 0.0)


# ---------------------------------------------------------------- 资金费率分位
def test_funding_percentile_needs_a_mostly_complete_month() -> None:
    assert ctx(replace(FULL, funding=funding([0.01] * 648))).funding_pctile == 50.0
    assert ctx(replace(FULL, funding=funding([0.01] * 647))).funding_pctile is None


def test_funding_percentile_weighs_each_hour_once() -> None:
    """采样有疏有密：每小时只取最后一个点，不让某几天的密集采样压过别的日子。"""
    rates = [0.0] * 360 + [0.02] * 359 + [0.01]
    dense = tuple(FundingSnap("binance", "BTC", END - H + i * MIN, 0.5, 8.0) for i in range(1, 60))
    merged = tuple(sorted((*funding(rates), *dense), key=lambda s: s.ts_ms))
    assert ctx(replace(FULL, funding=merged)).funding_pctile == pytest.approx(50.07, abs=0.01)


def test_funding_must_be_current_at_confirmation() -> None:
    stale = tuple(replace(s, ts_ms=s.ts_ms - 11 * MIN) for s in FULL.funding)
    assert ctx(replace(FULL, funding=stale)).funding_pctile is None
    fresh = tuple(replace(s, ts_ms=s.ts_ms - 10 * MIN) for s in FULL.funding)
    assert ctx(replace(FULL, funding=fresh)).funding_pctile is not None


# ---------------------------------------------------------------- 不看以后
def test_nothing_after_confirmation_is_used() -> None:
    """入参里混进确认时刻之后的数据（取数写错、时钟跳变）也不会改变结果。"""
    future = replace(
        FULL,
        bars=(*FULL.bars, replace(bar(0, 9e9), open_ms=END)),
        perp=(*FULL.perp, FlowHour(END, 9e9, 0.0, 60)),
        spot=(*FULL.spot, FlowHour(END, 9e9, 0.0, 60)),
        liq=(*FULL.liq, LiqBucket("binance", "BTC", END, 9e9, 9e9, 1, True, True)),
        funding=(*FULL.funding, FundingSnap("binance", "BTC", END + 1, 99.0, 8.0)),
    )
    assert ctx(future) == ctx(FULL)


def test_values_are_rounded_and_never_negative_zero() -> None:
    tiny = ctx(replace(FULL, perp=flow(-1e-9), spot=flow(1 / 3)))
    assert str(tiny.perp_net_btc) == "0.0"
    assert tiny.spot_net_btc == 4.0


def test_window_must_be_ordered() -> None:
    with pytest.raises(ValueError, match="窗口"):
        pivot_context(replace(FULL, start_ms=END), RULES)
