"""模型输入：5 分钟桶的触价口径、OI 取点与 1 小时分摊、主动占比、维持保证金率。"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise
from typing import Any

import pytest

from chain.calc.liq_est import Bucket5m, build_buckets, mmr_by_venue
from chain.domain import CexVenue, MktBar1m, MmrTier, OiPoint
from chain.testing import make_bars, make_oi_points

from .helpers import HOUR, MIN, RULES, START_MS, STEP


def _build(
    bars: Sequence[MktBar1m], oi: Sequence[OiPoint] = (), marks: Sequence[MktBar1m] = (),
    *, venue: CexVenue = "binance", start_ms: int = START_MS, end_ms: int = START_MS + HOUR,
) -> tuple[Bucket5m, ...]:  # fmt: skip
    return build_buckets(venue, bars, marks, oi, start_ms=start_ms, end_ms=end_ms, rules=RULES)


def _mark(minute: int, high: float, low: float) -> MktBar1m:
    return MktBar1m(
        "binance", "mark", "BTC", START_MS + minute * MIN, low, high, low, high, 0.0
    )  # fmt: skip


def test_buckets_are_complete_and_ascending() -> None:
    bars = [*make_bars(START_MS, [100.0] * 5), *make_bars(START_MS + 2 * STEP, [100.0] * 5)]
    out = _build(bars, end_ms=START_MS + 3 * STEP - 1)
    assert [b.open_ms for b in out] == [START_MS]  # 第 2 桶没有成交条，第 3 桶还没走完
    out = _build(bars, end_ms=START_MS + 3 * STEP)
    assert [b.open_ms for b in out] == [START_MS, START_MS + 2 * STEP]
    assert [m.typical for m in out[0].minutes] == [100.0] * 5


def test_touch_prices_prefer_mark_minute_by_minute() -> None:
    bars = make_bars(START_MS, [100.0, 200.0, 100.0, 100.0, 100.0])  # 每根 ±10
    (item,) = _build(bars, end_ms=START_MS + STEP)
    assert (item.high, item.low) == (210.0, 90.0)
    marks = [_mark(m, 120.0, 95.0) for m in range(5) if m != 3]
    (item,) = _build(bars, marks=marks, end_ms=START_MS + STEP)
    assert (item.high, item.low) == (120.0, 90.0)  # 第 4 分钟没有标记价，用成交条
    assert item.minutes[1].typical == 200.0  # 入场价恒用成交条


def test_five_minute_points_are_used_exactly() -> None:
    oi = make_oi_points("binance", START_MS, [1_000.0, 1_010.0, 1_030.0])
    first, second, third = _build(make_bars(START_MS, [100.0] * 15), oi)
    assert (first.oi_start, first.oi_end, first.oi_res) == (1_000.0, 1_010.0, "5m")
    assert (second.oi_start, second.oi_end) == (1_010.0, 1_030.0)
    assert (third.oi_start, third.oi_end, third.oi_res) == (1_030.0, None, "5m")


def test_hourly_change_is_spread_by_volume() -> None:
    closes = [100.0] * 60
    bars = [
        MktBar1m("okx", "perp", "BTC", b.open_ms, b.open, b.high, b.low, b.close,
                 30.0 if i < 5 else 10.0)
        for i, b in enumerate(make_bars(START_MS, closes, venue="okx"))
    ]  # fmt: skip
    oi = make_oi_points("okx", START_MS, [1_000.0, 1_140.0], res="1h")
    out = _build(bars, oi, venue="okx")
    assert {b.oi_res for b in out} == {"1h"}
    changes = [(b.oi_end or 0) - (b.oi_start or 0) for b in out]
    assert changes == pytest.approx([30.0] + [10.0] * 11)
    assert out[-1].oi_end == pytest.approx(1_140.0)
    for left, right in pairwise(out):
        assert left.oi_end == right.oi_start


def test_unfinished_hour_is_not_spread() -> None:
    bars = make_bars(START_MS, [100.0] * 60, venue="okx")
    oi = make_oi_points("okx", START_MS, [1_000.0, 1_120.0], res="1h")
    partial = _build(bars, oi, venue="okx", end_ms=START_MS + HOUR - MIN)
    assert {b.oi_start for b in partial} == {None}
    late_start = _build(bars, oi, venue="okx", start_ms=START_MS + STEP)
    assert {b.oi_start for b in late_start} == {None}


def test_five_minute_points_win_over_hourly() -> None:
    bars = make_bars(START_MS, [100.0] * 60, venue="okx")
    hourly = make_oi_points("okx", START_MS, [1_000.0, 1_120.0], res="1h")
    fine = make_oi_points("okx", START_MS, [500.0, 501.0])
    out = _build(bars, [*hourly, *fine], venue="okx")
    assert (out[0].oi_start, out[0].oi_end, out[0].oi_res) == (500.0, 501.0, "5m")
    assert out[1].oi_start == pytest.approx(1_010.0)
    assert out[1].oi_res == "1h"


def test_zero_volume_hour_is_spread_evenly() -> None:
    bars = [
        MktBar1m("okx", "perp", "BTC", b.open_ms, b.open, b.high, b.low, b.close, 0.0)
        for b in make_bars(START_MS, [100.0] * 60, venue="okx")
    ]
    oi = make_oi_points("okx", START_MS, [1_000.0, 1_120.0], res="1h")
    out = _build(bars, oi, venue="okx")
    assert [(b.oi_end or 0) - (b.oi_start or 0) for b in out] == pytest.approx([10.0] * 12)


def test_taker_share() -> None:
    (with_flow,) = _build(make_bars(START_MS, [100.0] * 5, net=5.0), end_ms=START_MS + STEP)
    assert with_flow.taker_buy_share == pytest.approx(0.75)  # 每根买 7.5 卖 2.5
    (without,) = _build(
        make_bars(START_MS, [100.0] * 5, venue="bybit"), venue="bybit", end_ms=START_MS + STEP
    )
    assert without.taker_buy_share is None


def test_other_venues_are_ignored_and_start_must_align() -> None:
    bars = make_bars(START_MS, [100.0] * 60, venue="bybit")
    assert _build(bars) == ()
    with pytest.raises(ValueError, match="对齐"):
        _build(bars, start_ms=START_MS + MIN)


def test_truncated_input_gives_a_prefix() -> None:
    bars = make_bars(START_MS, [100.0 + i % 7 for i in range(180)])
    oi = make_oi_points("binance", START_MS, [1_000.0 + 3 * i for i in range(37)])
    full = _build(bars, oi, end_ms=START_MS + 3 * HOUR)
    for cut in range(1, 37):
        at_ms = START_MS + cut * STEP
        seen = _build(
            [b for b in bars if b.open_ms < at_ms], [p for p in oi if p.ts_ms <= at_ms],
            end_ms=at_ms,
        )  # fmt: skip
        assert seen == full[:cut]


def _tier(venue: CexVenue, tier: int, mmr: float, **extra: Any) -> MmrTier:
    return MmrTier(venue, "BTC", tier, 1e6, mmr, 100.0, extra.get("as_of_ms", START_MS), "api")


def test_mmr_uses_first_tier_then_fallback() -> None:
    tiers = [_tier("bybit", 1, 0.0031), _tier("bybit", 2, 0.005), _tier("okx", 2, 0.005)]
    out = mmr_by_venue(tiers, ("okx", "binance", "bybit"), RULES)
    assert list(out.items()) == [("okx", 0.004), ("binance", 0.004), ("bybit", 0.0031)]
