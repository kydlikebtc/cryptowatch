"""全所 OI：现值与变化量、逐小时四象限归因、缺 CVD / 历史不足为 null、合计行与缺数场所的点名。"""

from __future__ import annotations

import logging
from collections.abc import Sequence

import pytest

from contract import OI_VENUES, OiFlow, OiRow, OiVenue
from market.calc.oi import oi_rows
from market.calc.types import OiInputs
from market.domain import Bar1m, OiSnap
from market.domain_p6 import TakerHour
from market.rules import MarketRules

NOW = 1_800_000_000_000  # 整点
HOUR_MS = 3_600_000
MIN_MS = 60_000
TOL_MS = 5 * MIN_MS
PRICE = 100_000.0

Hour = tuple[float, int, int]
"""(该小时 ΔOI, 价格方向, CVD 方向)；方向取 +1 / 0 / −1。"""

OPEN_LONG: Hour = (10.0, 1, 1)
CLOSE_LONG: Hour = (-10.0, -1, -1)
OPEN_SHORT: Hour = (10.0, -1, -1)
CLOSE_SHORT: Hour = (-10.0, 1, 1)


def _snap(ts_ms: int, base: float) -> OiSnap:
    return OiSnap("binance", "BTC", ts_ms, base, base * PRICE)


def _hour_bars(
    start_ms: int, px_dir: int, cvd_dir: int, *, flow: bool = True, minutes: int = 60
) -> list[Bar1m]:
    bars = []
    for m in range(minutes):
        close = PRICE + (px_dir * 50.0 if m == minutes - 1 else 0.0)
        buy = (2.0 + cvd_dir) if flow else None
        sell = 2.0 if flow else None
        bars.append(
            Bar1m(
                "binance",
                "perp",
                "BTC",
                start_ms + m * MIN_MS,
                PRICE,
                PRICE + 60,
                PRICE - 60,
                close,
                4.0,
                buy,
                sell,
            )
        )
    return bars


def _build(
    hours: Sequence[Hour], venue: OiVenue = "binance_usdm", *, flow: bool = True,
    now_ms: int = NOW, start_oi: float = 1000.0,
) -> OiInputs:  # fmt: skip
    """`hours` 是截至 `now_ms`（整点）的最近 N 个整点小时，升序。"""
    first = now_ms - len(hours) * HOUR_MS
    snaps = [_snap(first, start_oi)]
    bars: list[Bar1m] = []
    for i, (d_oi, px_dir, cvd_dir) in enumerate(hours):
        snaps.append(_snap(first + (i + 1) * HOUR_MS, snaps[-1].oi_base + d_oi))
        bars.extend(_hour_bars(first + i * HOUR_MS, px_dir, cvd_dir, flow=flow))
    return OiInputs(venue, snaps, bars)


def _row(rows: tuple[OiRow, ...], venue: str) -> OiRow:
    return next(r for r in rows if r.venue == venue)


def _calc(inputs: Sequence[OiInputs], rules: MarketRules, now_ms: int = NOW) -> tuple[OiRow, ...]:
    return oi_rows(inputs, now_ms, rules.oi, tolerance_ms=TOL_MS)


def _null_row(venue: OiVenue) -> OiRow:
    return OiRow(venue=venue, oi_btc=None, oi_usd_m=None, d4_btc=None, d24_btc=None,
                 d24_pct=None, flow_24h=None, verdict=None)  # fmt: skip


def test_rows_are_fixed_order_and_null_without_inputs(rules: MarketRules) -> None:
    rows = _calc([], rules)
    assert tuple(r.venue for r in rows) == OI_VENUES
    assert rows == tuple(
        _null_row(v)
        for v in ("total", "binance_usdm", "bybit", "okx", "binance_coinm", "hyperliquid")
    )
    assert _calc([OiInputs("okx", [], [])], rules) == rows


def test_current_value_and_deltas_match_hand_calculation(rules: MarketRules) -> None:
    snaps = [
        _snap(NOW - 24 * HOUR_MS, 800.0), _snap(NOW - 4 * HOUR_MS, 950.0),
        OiSnap("binance", "BTC", NOW, 1000.0, 101_500_000.0),
    ]  # fmt: skip
    row = _row(_calc([OiInputs("bybit", snaps, [])], rules), "bybit")
    assert row.oi_btc == 1000.0
    assert row.oi_usd_m == pytest.approx(101.5)
    assert row.d4_btc == pytest.approx(50.0)
    assert row.d24_btc == pytest.approx(200.0)
    assert row.d24_pct == pytest.approx(25.0)
    assert (row.flow_24h, row.verdict) == (None, None)


@pytest.mark.parametrize(
    ("offset_ms", "has_value"),
    [(0, True), (TOL_MS, True), (-TOL_MS, True), (TOL_MS + 1, False), (-TOL_MS - 1, False)],
)
def test_lookback_tolerance_boundary(rules: MarketRules, offset_ms: int, has_value: bool) -> None:
    snaps = [_snap(NOW - 4 * HOUR_MS + offset_ms, 900.0), _snap(NOW, 1000.0)]
    row = _row(_calc([OiInputs("okx", snaps, [])], rules), "okx")
    assert (row.d4_btc is not None) is has_value
    assert (row.d24_btc, row.d24_pct) == (None, None)


@pytest.mark.parametrize(("age_ms", "is_fresh"), [(TOL_MS, True), (TOL_MS + 1, False)])
def test_stale_latest_snapshot_is_not_passed_off_as_current(
    rules: MarketRules, age_ms: int, is_fresh: bool
) -> None:
    row = _row(_calc([OiInputs("okx", [_snap(NOW - age_ms, 1000.0)], [])], rules), "okx")
    assert (row.oi_btc is not None) is is_fresh
    assert (row.oi_usd_m is not None) is is_fresh


def test_d24_pct_is_null_when_past_oi_is_zero(rules: MarketRules) -> None:
    snaps = [_snap(NOW - 24 * HOUR_MS, 0.0), _snap(NOW, 10.0)]
    row = _row(_calc([OiInputs("okx", snaps, [])], rules), "okx")
    assert row.d24_btc == pytest.approx(10.0)
    assert row.d24_pct is None


def test_four_quadrant_attribution(rules: MarketRules) -> None:
    hours = [OPEN_LONG] * 9 + [CLOSE_LONG] * 6 + [OPEN_SHORT] * 5 + [CLOSE_SHORT] * 4
    row = _row(_calc([_build(hours)], rules), "binance_usdm")
    assert row.flow_24h == OiFlow(
        open_long=90.0, close_long=60.0, open_short=50.0, close_short=40.0, unknown=0.0
    )
    assert row.verdict == "多空交织"  # 最大一类 90/240 = 37.5% < 40%


@pytest.mark.parametrize(
    ("hour", "bucket"),
    [
        ((7.0, 1, 1), "open_long"),
        ((-7.0, -1, -1), "close_long"),
        ((7.0, -1, -1), "open_short"),
        ((-7.0, 1, 1), "close_short"),
        ((7.0, 1, 0), "open_long"),  # CVD 持平不算相反
        ((7.0, 1, -1), "unknown"),  # 价涨但主动卖出占优
        ((-7.0, -1, 1), "unknown"),
        ((7.0, 0, 1), "unknown"),  # 价格没动，无法归因
    ],
)
def test_single_hour_classification(rules: MarketRules, hour: Hour, bucket: str) -> None:
    quiet: Hour = (0.0, 1, 1)
    row = _row(_calc([_build([quiet] * 23 + [hour])], rules), "binance_usdm")
    assert row.flow_24h is not None
    flow = row.flow_24h.model_dump()
    assert flow.pop(bucket) == pytest.approx(7.0)
    assert all(value == 0.0 for value in flow.values())


def test_flow_sums_equal_total_absolute_oi_change(rules: MarketRules) -> None:
    hours: list[Hour] = [
        ((-1) ** i * (3.0 + i), 1 if i % 3 else -1, 1 if i % 4 else -1) for i in range(24)
    ]
    row = _row(_calc([_build(hours)], rules), "binance_usdm")
    assert row.flow_24h is not None
    assert sum(row.flow_24h.model_dump().values()) == pytest.approx(sum(abs(h[0]) for h in hours))


@pytest.mark.parametrize(
    ("top", "verdict"), [(40.0, "开多为主"), (39.0, "多空交织"), (70.0, "开多为主")]
)
def test_verdict_dominant_share_boundary(rules: MarketRules, top: float, verdict: str) -> None:
    # 四类各一小时，其余 20 小时 ΔOI 为 0：开多占比 = top ÷ 100。
    rest = (100.0 - top) / 3
    hours: list[Hour] = [(0.0, 1, 1)] * 20 + [
        (top, 1, 1), (-rest, -1, -1), (rest, -1, -1), (-rest, 1, 1),
    ]  # fmt: skip
    row = _row(_calc([_build(hours)], rules), "binance_usdm")
    assert row.verdict == verdict


@pytest.mark.parametrize(
    ("hour", "verdict"),
    [(CLOSE_LONG, "平多为主"), (OPEN_SHORT, "开空为主"), (CLOSE_SHORT, "平空为主"),
     ((10.0, 1, -1), "方向不明")],
)  # fmt: skip
def test_verdict_labels(rules: MarketRules, hour: Hour, verdict: str) -> None:
    assert _row(_calc([_build([hour] * 24)], rules), "binance_usdm").verdict == verdict


def test_all_quiet_hours_give_zero_flow_and_mixed_verdict(rules: MarketRules) -> None:
    row = _row(_calc([_build([(0.0, 1, 1)] * 24)], rules), "binance_usdm")
    assert row.flow_24h == OiFlow(
        open_long=0.0, close_long=0.0, open_short=0.0, close_short=0.0, unknown=0.0
    )
    assert row.verdict == "多空交织"


def test_venue_without_cvd_has_null_flow(rules: MarketRules) -> None:
    row = _row(_calc([_build([OPEN_LONG] * 24, "bybit", flow=False)], rules), "bybit")
    assert row.oi_btc == pytest.approx(1240.0)
    assert row.d24_btc == pytest.approx(240.0)
    assert (row.flow_24h, row.verdict) == (None, None)


def _drop_flow(inputs: OiInputs, hours_from_end: Sequence[int], minutes: int) -> OiInputs:
    """把指定小时（距 NOW 的小时序号，1 = 最近一小时）里的 `minutes` 根 1m 条换成没有买卖量的。"""
    targets = {
        NOW - h * HOUR_MS + m * MIN_MS for h in hours_from_end for m in range(17, 17 + minutes)
    }
    bars = [
        Bar1m(b.venue, b.market, b.symbol, b.open_ms, b.open, b.high, b.low, b.close, b.vol_base)
        if b.open_ms in targets else b
        for b in inputs.bars
    ]  # fmt: skip
    return OiInputs(inputs.venue, inputs.snaps, bars)


@pytest.mark.parametrize(("skipped", "has_flow"), [(0, True), (4, True), (5, False)])
def test_min_hours_boundary(rules: MarketRules, skipped: int, has_flow: bool) -> None:
    # 默认 min_hours = 20：缺买卖量的分钟太多（剩 54 分钟）的小时整小时跳过，不计入任何一类。
    inputs = _drop_flow(_build([OPEN_LONG] * 24), range(1, skipped + 1), 6)
    row = _row(_calc([inputs], rules), "binance_usdm")
    if has_flow:
        assert row.flow_24h is not None
        assert row.flow_24h.open_long == pytest.approx(10.0 * (24 - skipped))
        assert row.verdict == "开多为主"
    else:
        assert (row.flow_24h, row.verdict) == (None, None)


@pytest.mark.parametrize(("with_flow", "hours"), [(60, 24), (55, 24), (54, 23)])
def test_an_hour_needs_55_minutes_of_flow(rules: MarketRules, with_flow: int, hours: int) -> None:
    """P5 规格 2.2：60 根价格仍须齐全，有买卖量的够 `min_hour_minutes`（55）根即可归因。"""
    assert rules.oi.min_hour_minutes == 55
    inputs = _drop_flow(_build([OPEN_LONG] * 24), [3], 60 - with_flow)
    row = _row(_calc([inputs], rules), "binance_usdm")
    assert row.flow_24h is not None
    assert row.flow_24h.open_long == pytest.approx(10.0 * hours)


def test_partial_flow_hours_use_the_present_minutes_without_scaling(rules: MarketRules) -> None:
    """缺的几分钟既不按 0 猜也不放大：方向只由现有分钟的净量之和决定，数量仍是整小时的 |ΔOI|。"""
    full = _build([OPEN_LONG] * 24)
    hour = NOW - HOUR_MS
    # 最后一小时：前 5 分钟大额净卖出，其余 55 分钟各净买入 1 → 合计为负，与涨价反向
    bars = [
        Bar1m(b.venue, b.market, b.symbol, b.open_ms, b.open, b.high, b.low, b.close, b.vol_base,
              1.0, 101.0) if hour <= b.open_ms < hour + 5 * MIN_MS else b
        for b in full.bars
    ]  # fmt: skip
    against = _row(_calc([OiInputs("binance_usdm", full.snaps, bars)], rules), "binance_usdm")
    assert against.flow_24h is not None
    assert (against.flow_24h.open_long, against.flow_24h.unknown) == (230.0, 10.0)

    # 同样的 5 分钟没有买卖量：只看其余 55 分钟的净买入，仍记开多
    unknown = [
        Bar1m(b.venue, b.market, b.symbol, b.open_ms, b.open, b.high, b.low, b.close, b.vol_base)
        if hour <= b.open_ms < hour + 5 * MIN_MS else b
        for b in full.bars
    ]  # fmt: skip
    with_gap = _row(_calc([OiInputs("binance_usdm", full.snaps, unknown)], rules), "binance_usdm")
    assert with_gap.flow_24h is not None
    assert (with_gap.flow_24h.open_long, with_gap.flow_24h.unknown) == (240.0, 0.0)


def test_hours_with_missing_bars_or_oi_are_skipped(rules: MarketRules) -> None:
    full = _build([OPEN_LONG] * 24)
    gap_start = NOW - 2 * HOUR_MS
    bars = [b for b in full.bars if b.open_ms != gap_start + 30 * MIN_MS]
    snaps = [s for s in full.snaps if s.ts_ms != NOW - 5 * HOUR_MS]
    row = _row(_calc([OiInputs("binance_usdm", snaps, bars)], rules), "binance_usdm")
    assert row.flow_24h is not None
    # 缺 1m 条的小时跳过 1 个；缺 OI 快照影响以它为端点的前后两个小时。
    assert row.flow_24h.open_long == pytest.approx(10.0 * 21)


def test_history_shorter_than_min_hours_gives_null_flow(rules: MarketRules) -> None:
    row = _row(_calc([_build([OPEN_LONG] * 19)], rules), "binance_usdm")
    assert row.oi_btc is not None
    assert (row.flow_24h, row.verdict) == (None, None)


def test_flat_oi_threshold_excludes_small_hours(rules: MarketRules) -> None:
    strict = rules.model_copy(update={"oi": rules.oi.model_copy(update={"flat_oi_base": 5.0})})
    hours: list[Hour] = [(4.999, 1, 1)] * 12 + [(5.0, -1, -1)] * 12
    row = _row(_calc([_build(hours)], strict), "binance_usdm")
    assert row.flow_24h is not None
    assert row.flow_24h.open_long == 0.0
    assert row.flow_24h.open_short == pytest.approx(60.0)


def test_hours_are_aligned_to_the_clock_when_now_is_not(rules: MarketRules) -> None:
    inputs = _build([OPEN_LONG] * 23 + [CLOSE_SHORT])
    later = NOW + 20 * MIN_MS
    snaps = [*inputs.snaps, _snap(later, inputs.snaps[-1].oi_base + 999.0)]
    bars = [*inputs.bars, *_hour_bars(NOW, -1, -1, minutes=19)]
    row = _row(_calc([OiInputs("binance_usdm", snaps, bars)], rules, later), "binance_usdm")
    assert row.flow_24h is not None
    # 进行中的那个不完整小时（及其 999 的 ΔOI）不参与归因。
    assert row.flow_24h.open_long == pytest.approx(230.0)
    assert row.flow_24h.close_short == pytest.approx(10.0)
    assert sum(row.flow_24h.model_dump().values()) == pytest.approx(240.0)


def _five_venues(**overrides: OiInputs) -> list[OiInputs]:
    """五个场所都有现值与完整历史的输入；`overrides` 按场所名替换其中几份。"""
    base = {
        "binance_usdm": _build([OPEN_LONG] * 24, "binance_usdm", start_oi=1000.0),
        "bybit": _build([CLOSE_LONG] * 24, "bybit", start_oi=600.0),
        "okx": _build([OPEN_SHORT] * 24, "okx", flow=False, start_oi=400.0),
        "binance_coinm": _build([OPEN_LONG] * 24, "binance_coinm", flow=False, start_oi=100.0),
        "hyperliquid": _build([OPEN_LONG] * 24, "hyperliquid", flow=False, start_oi=50.0),
    }
    return list({**base, **overrides}.values())


def test_total_row_sums_all_venues(rules: MarketRules) -> None:
    rows = _calc(_five_venues(), rules)
    total = _row(rows, "total")
    assert total.oi_btc == pytest.approx(1240.0 + 360.0 + 640.0 + 340.0 + 290.0)
    assert total.oi_usd_m == pytest.approx(2870.0 * PRICE / 1e6)
    assert total.d4_btc == pytest.approx(40.0 - 40.0 + 40.0 + 40.0 + 40.0)
    assert total.d24_btc == pytest.approx(240.0 * 3)
    assert total.d24_pct == pytest.approx(720.0 / 2150.0 * 100)
    assert total.flow_24h == OiFlow(
        open_long=240.0, close_long=240.0, open_short=0.0, close_short=0.0, unknown=0.0
    )
    assert total.verdict == "开多为主"


def test_total_sums_the_present_venues_and_names_the_missing_ones(
    rules: MarketRules, caplog: pytest.LogCaptureFixture
) -> None:
    """P5 规格 1.3：某所现值缺失（最新快照过旧）时，合计为其余场所之和，并点名缺的那一所。"""
    stale_okx = OiInputs("okx", [_snap(NOW - 20 * MIN_MS, 30_000.0)], [])
    with caplog.at_level(logging.WARNING, logger="market.calc.oi"):
        rows = _calc(_five_venues(okx=stale_okx), rules)
    total = _row(rows, "total")
    assert _row(rows, "okx").oi_btc is None
    assert total.missing_venues == ("okx",)
    assert total.oi_btc == pytest.approx(1240.0 + 360.0 + 340.0 + 290.0)
    assert total.oi_usd_m == pytest.approx(2230.0 * PRICE / 1e6)
    # 变化量也只算这四所，与合计是同一组场所
    assert total.d4_btc == pytest.approx(40.0 - 40.0 + 40.0 + 40.0)
    assert total.d24_btc == pytest.approx(240.0 - 240.0 + 240.0 + 240.0)
    assert total.d24_pct == pytest.approx(480.0 / 1750.0 * 100)
    assert total.flow_24h is not None
    assert all(row.missing_venues == () for row in rows if row.venue != "total")
    partial = [r for r in caplog.records if r.getMessage() == "oi_total_partial"]
    assert [r.ctx["missing_venues"] for r in partial] == [["okx"]]  # type: ignore[attr-defined]


def test_missing_venues_follow_the_contract_order(rules: MarketRules) -> None:
    rows = _calc([OiInputs("okx", [_snap(NOW, 50.0)], [])], rules)
    total = _row(rows, "total")
    assert total.oi_btc == 50.0
    assert total.oi_usd_m == pytest.approx(50.0 * PRICE / 1e6)
    assert total.missing_venues == ("binance_usdm", "bybit", "binance_coinm", "hyperliquid")
    assert total.missing_venues == tuple(v for v in OI_VENUES if v not in ("total", "okx"))
    assert (total.d4_btc, total.d24_btc, total.d24_pct) == (None, None, None)
    assert (total.flow_24h, total.verdict) == (None, None)
    assert _row(rows, "binance_coinm") == _null_row("binance_coinm")


def test_total_is_null_and_names_nobody_when_every_venue_is_missing(
    rules: MarketRules, caplog: pytest.LogCaptureFixture
) -> None:
    stale = [_snap(NOW - 20 * MIN_MS, 100.0)]
    with caplog.at_level(logging.WARNING, logger="market.calc.oi"):
        rows = _calc([OiInputs(v, stale, []) for v in ("binance_usdm", "bybit")], rules)
    assert _row(rows, "total") == _null_row("total")
    assert "oi_total_partial" not in {r.getMessage() for r in caplog.records}


def test_total_names_nobody_when_every_venue_has_a_value(rules: MarketRules) -> None:
    assert _row(_calc(_five_venues(), rules), "total").missing_venues == ()


def test_total_deltas_need_every_counted_venue_so_they_match_the_level(rules: MarketRules) -> None:
    """M-2：某所有现值但没有 24h 前快照时，合计的 Δ24h 为 null（不与含该所的现值并排）。"""
    young_hl = OiInputs("hyperliquid", [_snap(NOW - 4 * HOUR_MS, 40.0), _snap(NOW, 50.0)], [])
    total = _row(_calc(_five_venues(hyperliquid=young_hl), rules), "total")
    assert total.oi_btc == pytest.approx(1240.0 + 360.0 + 640.0 + 340.0 + 50.0)
    assert total.missing_venues == ()
    assert total.d4_btc == pytest.approx(40.0 - 40.0 + 40.0 + 40.0 + 10.0)
    assert (total.d24_btc, total.d24_pct) == (None, None)


def test_hour_direction_uses_the_hour_open_not_the_first_close(rules: MarketRules) -> None:
    """M-5：小时方向 = 末根收盘 − 首根**开盘**。开 100000、首分钟收 100100、末分钟收 100050：

    小时是涨的；CVD 为负（与价格反向）→ unknown，而不是按「跌」记成开空。
    """
    first = NOW - 24 * HOUR_MS
    snaps = [_snap(first + i * HOUR_MS, 1000.0 + 10.0 * i) for i in range(25)]
    bars: list[Bar1m] = []
    for hour in range(24):
        for m in range(60):
            close = PRICE + (100.0 if m == 0 else 50.0)
            open_ = PRICE if m == 0 else close
            bars.append(
                Bar1m(
                    "binance",
                    "perp",
                    "BTC",
                    first + hour * HOUR_MS + m * MIN_MS,
                    open_,
                    PRICE + 120,
                    PRICE - 20,
                    close,
                    4.0,
                    1.0,
                    3.0,
                )
            )
    flow = _row(_calc([OiInputs("binance_usdm", snaps, bars)], rules), "binance_usdm").flow_24h
    assert flow == OiFlow(
        open_long=0.0, close_long=0.0, open_short=0.0, close_short=0.0, unknown=240.0
    )


def test_invalid_venues_are_rejected(rules: MarketRules) -> None:
    with pytest.raises(ValueError, match="okx"):
        _calc([OiInputs("okx", [], []), OiInputs("okx", [], [])], rules)
    with pytest.raises(ValueError, match="total"):
        _calc([OiInputs("total", [], [])], rules)
    with pytest.raises(ValueError, match="tolerance_ms"):
        oi_rows([], NOW, rules.oi, tolerance_ms=-1)


# ---------------------------------------------------------------- 官方小时值顶替不齐的分钟
def _official(hours_from_end: Sequence[int], cvd_dir: int) -> tuple[TakerHour, ...]:
    return tuple(
        TakerHour("okx", "perp", "BTC", NOW - h * HOUR_MS, 200.0 + cvd_dir, 200.0)
        for h in sorted(hours_from_end, reverse=True)
    )


def _okx(inputs: OiInputs, hours: Sequence[TakerHour]) -> OiInputs:
    return OiInputs("okx", inputs.snaps, inputs.bars, hours)


def test_official_hours_stand_in_for_hours_with_too_few_minutes(
    rules: MarketRules, caplog: pytest.LogCaptureFixture
) -> None:
    short = _drop_flow(_build([OPEN_LONG] * 24, "okx"), range(1, 7), 10)
    assert _row(_calc([short], rules), "okx").flow_24h is None  # 只剩 18 个小时，不够 20

    with caplog.at_level(logging.INFO):
        row = _row(_calc([_okx(short, _official(range(1, 7), 1))], rules), "okx")
    assert row.flow_24h is not None
    assert row.flow_24h.open_long == pytest.approx(240.0)
    [log] = [r.ctx for r in caplog.records if r.getMessage() == "oi_flow_uses_official_hours"]  # type: ignore[attr-defined]
    assert (log["venue"], log["minute_hours"], log["official_hours"]) == ("okx", 18, 6)


def test_minutes_win_over_the_official_hour_when_there_are_enough_of_them(
    rules: MarketRules, caplog: pytest.LogCaptureFixture
) -> None:
    """逐分钟的够 55 分钟就用逐分钟的：官方值方向相反也不看，两者不混加。"""
    partial = _drop_flow(_build([OPEN_LONG] * 24, "okx"), [1], 5)
    with caplog.at_level(logging.INFO):
        row = _row(_calc([_okx(partial, _official([1], -1))], rules), "okx")
    assert row.flow_24h is not None
    assert (row.flow_24h.open_long, row.flow_24h.unknown) == (240.0, 0.0)
    assert "oi_flow_uses_official_hours" not in caplog.text


def test_the_official_hour_sets_the_direction(rules: MarketRules) -> None:
    """官方值净卖出而价格上涨：记不明，和逐分钟的判法一样。"""
    short = _drop_flow(_build([OPEN_LONG] * 24, "okx"), [1], 10)
    row = _row(_calc([_okx(short, _official([1], -1))], rules), "okx")
    assert row.flow_24h is not None
    assert (row.flow_24h.open_long, row.flow_24h.unknown) == (230.0, 10.0)


def test_an_official_hour_does_not_replace_missing_prices_or_oi(rules: MarketRules) -> None:
    full = _build([OPEN_LONG] * 24, "okx")
    bars = [b for b in full.bars if b.open_ms != NOW - 2 * HOUR_MS + 30 * MIN_MS]
    inputs = OiInputs("okx", full.snaps, bars, _official([2], 1))
    row = _row(_calc([inputs], rules), "okx")
    assert row.flow_24h is not None
    assert row.flow_24h.open_long == pytest.approx(230.0)


def test_coin_margined_bars_with_taker_volume_are_attributed(rules: MarketRules) -> None:
    row = _row(_calc([_build([CLOSE_LONG] * 24, "binance_coinm")], rules), "binance_coinm")
    assert row.flow_24h is not None
    assert row.flow_24h.close_long == pytest.approx(240.0)


# ---------------------------------------------------------------- 币本位：ΔOI 按张数算
def _coinm_snap(ts_ms: int, contracts: float, price: float) -> OiSnap:
    """反向合约：张数 × 100 美元面值是定值，币数量随价格反着变。"""
    return OiSnap("binance_coinm", "BTC", ts_ms, contracts * 100.0 / price, contracts * 100.0)


def _coinm(contracts: Sequence[float], prices: Sequence[float], hour: Hour) -> OiInputs:
    """`contracts` / `prices` 各 25 个整点值，每小时的价格与主动量方向都取 `hour`。"""
    first = NOW - 24 * HOUR_MS
    snaps = [
        _coinm_snap(first + i * HOUR_MS, c, p)
        for i, (c, p) in enumerate(zip(contracts, prices, strict=True))
    ]
    return OiInputs("binance_coinm", snaps, _build([hour] * 24, "binance_coinm").bars)


def test_a_price_move_alone_is_not_a_coin_margined_position_change(rules: MarketRules) -> None:
    """张数没动、只是涨价：币数量每小时都在降，但没有人平仓，不能记成平空。"""
    prices = [PRICE * 1.01**i for i in range(25)]
    inputs = _coinm([1_000_000.0] * 25, prices, OPEN_LONG)
    assert inputs.snaps[-1].oi_base < inputs.snaps[0].oi_base * 0.8
    row = _row(_calc([inputs], rules), "binance_coinm")
    assert row.flow_24h == OiFlow(
        open_long=0.0, close_long=0.0, open_short=0.0, close_short=0.0, unknown=0.0
    )


def test_coin_margined_flow_is_contracts_at_the_closing_price(rules: MarketRules) -> None:
    """每小时多开 5000 张（50 万美元）同时涨 1%：是开多，按小时末价折成币。"""
    prices = [PRICE * 1.01**i for i in range(25)]
    contracts = [1_000_000.0 + 5_000.0 * i for i in range(25)]
    row = _row(_calc([_coinm(contracts, prices, OPEN_LONG)], rules), "binance_coinm")
    assert row.flow_24h is not None
    assert row.flow_24h.open_long == pytest.approx(sum(500_000.0 / p for p in prices[1:]))
    assert row.flow_24h.close_short == 0.0
    # 现值与变化量仍是币数量，口径不变
    assert row.d24_btc == pytest.approx(
        contracts[-1] * 100 / prices[-1] - contracts[0] * 100 / PRICE
    )


def test_linear_venues_still_use_the_coin_amount(rules: MarketRules) -> None:
    """U 本位的张数就是币数量：涨价让美元名义变大，不能当成开仓。"""
    prices = [PRICE * 1.01**i for i in range(25)]
    snaps = [
        OiSnap("okx", "BTC", NOW - (24 - i) * HOUR_MS, 1000.0, 1000.0 * p)
        for i, p in enumerate(prices)
    ]
    inputs = OiInputs("okx", snaps, _build([OPEN_LONG] * 24, "okx").bars)
    row = _row(_calc([inputs], rules), "okx")
    assert row.flow_24h is not None
    assert row.flow_24h.open_long == 0.0


def test_an_empty_coin_margined_book_has_no_price_to_convert_with(rules: MarketRules) -> None:
    contracts = [1_000_000.0] * 24 + [0.0]
    row = _row(_calc([_coinm(contracts, [PRICE] * 25, CLOSE_LONG)], rules), "binance_coinm")
    assert row.flow_24h is not None
    assert row.flow_24h.close_long == pytest.approx(1000.0)
