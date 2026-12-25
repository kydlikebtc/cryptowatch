"""已扫的带：合并、排序上限、实际强平额对照与下限标记。"""

from __future__ import annotations

from typing import Any

import pytest

from chain.calc.liq_est import LiqEstState, SweptLot, build_liq_est_block
from chain.calc.liq_est.types import OiTrack, SweptPart
from chain.domain import CexVenue, LiqMinute, LiqOrder
from contract import LIQ_PROFILES, LiqProfileId, PositionSide, SweptBand

from .helpers import HOUR, MIN, RULES, START_MS, STEP, liq_inputs

TS = START_MS + 100 * HOUR


def _lot(
    ts_ms: int = TS, px: float = 95_000.0, *, usd: float = 1e6, side: PositionSide = "long",
    profile: LiqProfileId = "short", venue: CexVenue = "binance", rel: float = 50.0,
) -> SweptLot:  # fmt: skip
    parts = (SweptPart(venue, 25, usd),)
    return SweptLot(ts_ms, px, side, profile, usd * 0.3, rel, "med", parts)


def _swept(*lots: SweptLot, venues: tuple[CexVenue, ...] = ("binance",), **extra: Any) -> (
    tuple[SweptBand, ...]
):  # fmt: skip
    tracks = tuple(OiTrack(p, v, ((0, 10_000),)) for p in LIQ_PROFILES for v in venues)
    ordered = tuple(sorted(lots, key=lambda x: (x.ts_ms, x.profile, x.side, x.px)))
    state = LiqEstState(RULES.rule_version, TS + HOUR, ordered, (), tracks)
    extra = {"liq_minutes": None, **extra}
    return build_liq_est_block(liq_inputs(state, **extra), RULES).swept


def _rows(
    venue: CexVenue, first: int = -5, count: int = 10, *, long: float = 1_000.0,
    short: float = 7.0, complete: bool = True, lower: bool = False,
) -> list[LiqMinute]:  # fmt: skip
    return [
        LiqMinute(venue, "BTC", TS + (first + i) * MIN, long, short, complete, lower)
        for i in range(count)
    ]


def test_adjacent_bins_swept_in_consecutive_buckets_are_one_band() -> None:
    (band,) = _swept(
        _lot(TS, 95_100.0, rel=40), _lot(TS + STEP, 95_050.0, usd=3e6, rel=70),
        _lot(TS + 2 * STEP, 95_000.0, rel=55),
    )  # fmt: skip
    assert (band.ts_ms, band.px, band.rel) == (TS, 95_050.0, 70.0)
    assert (band.end_ms, band.px_lo, band.px_hi) == (TS + 2 * STEP, 95_000.0, 95_150.0)
    assert band.model_usd_m is None


def test_single_bin_swept_in_one_bucket_spans_just_that_bin() -> None:
    (band,) = _swept(_lot(TS, 95_000.0))
    assert (band.ts_ms, band.end_ms) == (TS, TS)
    assert (band.px, band.px_lo, band.px_hi) == (95_000.0, 95_000.0, 95_050.0)


@pytest.mark.parametrize(
    "other",
    [
        _lot(TS + 2 * STEP, 95_050.0),
        _lot(TS + STEP, 95_100.0),
        _lot(TS, 95_050.0, profile="major"),
        _lot(TS, 95_050.0, side="short"),
    ],
    ids=["later", "gap-in-price", "profile", "side"],
)
def test_unrelated_sweeps_stay_apart(other: SweptLot) -> None:
    assert len(_swept(_lot(), other)) == 2


def test_order_and_cap() -> None:
    bands = _swept(*(_lot(TS - i * HOUR // 2, 90_000.0 + 500 * i) for i in range(70)))
    assert len(bands) == RULES.swept.max_items
    assert [b.ts_ms for b in bands] == [TS - i * HOUR // 2 for i in range(60)]


def test_weak_or_foreign_sweeps_are_not_listed() -> None:
    weak = SweptLot(TS, 95_000.0, "long", "short", 1e6, 10.0)
    assert _swept(weak) == ()
    assert _swept(_lot(venue="okx")) == ()
    assert len(_swept(_lot(venue="okx"), venues=("binance", "okx"))) == 1


def test_actual_amount_sums_the_ten_minutes_around_the_touch() -> None:
    rows = [*_rows("bybit", -6, 12), *_rows("binance", -5, 10, long=500.0)]
    (band,) = _swept(_lot(), liq_minutes=tuple(sorted(rows, key=lambda r: r.open_ms)))
    assert band.actual_usd_m == pytest.approx((10 * 1_000 + 10 * 500) / 1e6)
    assert band.actual_lower_bound is False
    (short,) = _swept(_lot(side="short"), liq_minutes=tuple(_rows("bybit")))
    assert short.actual_usd_m == pytest.approx(70 / 1e6, abs=1e-4)


def _two_bucket_band(rows: list[LiqMinute], *orders: LiqOrder) -> SweptBand:
    """最重的一档在第二个 5 分钟桶才被扫到的带：窗口应为首桶前 5 分钟到末桶后 5 分钟。"""
    lots = (_lot(TS, 95_050.0), _lot(TS + STEP, 95_000.0, usd=5e6))
    (band,) = _swept(*lots, liq_minutes=tuple(rows), liq_orders=orders)
    assert (band.ts_ms, band.px, band.end_ms) == (TS, 95_000.0, TS + STEP)
    return band


def test_actual_amount_covers_the_whole_sweep_not_just_its_first_bucket() -> None:
    """带是跨桶合成的：最重那一档扫到时的强平也要算进去，否则与整条带的模型额对不上。"""
    rows = [LiqMinute("bybit", "BTC", TS + m * MIN, 2.0**(m + 6), 0.0, True, False)
            for m in range(-6, 12)]  # fmt: skip
    band = _two_bucket_band(rows)
    # 窗口 [TS − 5 分钟, TS + 10 分钟)：两头各多给的一分钟都不算
    assert band.actual_usd_m == pytest.approx(sum(2.0**k for k in range(1, 16)) / 1e6, abs=1e-4)
    assert band.actual_lower_bound is False


@pytest.mark.parametrize("count", [10, 14], ids=["only-first-bucket", "one-minute-short"])
def test_minutes_missing_late_in_the_sweep_make_it_a_lower_bound(count: int) -> None:
    """按整段 15 分钟核对：只有首桶前后的 10 分钟齐，不能当成收全了（末桶刚走完时就是这样）。"""
    assert _two_bucket_band(_rows("bybit", -5, count)).actual_lower_bound is True
    assert _two_bucket_band(_rows("bybit", -5, 15)).actual_lower_bound is False


def test_priced_orders_are_taken_from_the_whole_sweep_too() -> None:
    orders = (_order("okx", -6), _order("okx", -5), _order("okx", 9), _order("okx", 10))
    band = _two_bucket_band(_rows("bybit", -5, 15, long=0.0), *orders)
    assert band.actual_usd_m == pytest.approx(0.4)
    assert band.actual_lower_bound is True


@pytest.mark.parametrize(
    "rows",
    [
        _rows("binance", lower=True),
        _rows("bybit", complete=False),
        _rows("bybit", -5, 9),
        [*_rows("bybit"), *_rows("binance", -600, 10)],
    ],
    ids=["sampled", "broken", "missing-minute", "venue-dark"],
)
def test_actual_amount_is_flagged_as_a_lower_bound(rows: list[LiqMinute]) -> None:
    (band,) = _swept(_lot(), liq_minutes=tuple(rows))
    assert band.actual_usd_m is not None
    assert band.actual_lower_bound is True


def _order(venue: CexVenue, minute: int, side: PositionSide = "long") -> LiqOrder:
    return LiqOrder(venue, "BTC", TS + minute * MIN, side, 2.0, 100_000.0, "bankruptcy")


def test_priced_orders_fill_in_for_venues_without_minute_rows() -> None:
    orders = (
        _order("bybit", 0), _order("okx", -6), _order("okx", -5), _order("okx", 1, "short"),
        _order("okx", 4), _order("okx", 5),
    )  # fmt: skip
    (band,) = _swept(_lot(), liq_minutes=tuple(_rows("bybit")), liq_orders=orders)
    assert band.actual_usd_m == pytest.approx(0.01 + 0.4)  # bybit 已有逐分钟桶，不重复计
    assert band.actual_lower_bound is True


def test_no_data_is_null_not_zero() -> None:
    (none,) = _swept(_lot(), liq_minutes=None, liq_orders=(_order("okx", 0),))
    assert (none.actual_usd_m, none.actual_lower_bound) == (None, False)
    (outside,) = _swept(_lot(), liq_minutes=tuple(_rows("bybit", -600, 10)))
    assert outside.actual_usd_m is None
    (quiet,) = _swept(_lot(), liq_minutes=tuple(_rows("bybit", long=0.0)))
    assert (quiet.actual_usd_m, quiet.actual_lower_bound) == (0.0, False)
