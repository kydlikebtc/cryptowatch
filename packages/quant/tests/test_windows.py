"""因子共用的取数小工具。"""

from __future__ import annotations

import dataclasses

import pytest

from quant.asof import AsOf
from quant.factors.windows import (
    atr_at,
    grid_point,
    hour_slots,
    latest_point,
    price_at,
    wilder_atr,
)
from quant.series import DAY_MS, HOUR_MS, TF_MS, Bar, Point, Tf

from .fakes import FakeReader, make_bar

T = 1_000 * 4 * HOUR_MS
M15 = TF_MS["15m"]


def _asof(bars: dict[tuple[str, str, Tf], tuple[Bar, ...]] | None = None, **points: object) -> AsOf:
    series = {k: v for k, v in points.items() if isinstance(v, tuple)}
    return AsOf(FakeReader(bar_series=bars or {}, point_series=series), T, strict=True)


def test_latest_point_distinguishes_fresh_stale_and_absent() -> None:
    old = Point(T - 5 * HOUR_MS, T - 5 * HOUR_MS, 1.0, None)
    new = Point(T - HOUR_MS, T - HOUR_MS, 2.0, None)
    view = _asof(dvol=(old, new))
    assert latest_point(view, "dvol", T, 2 * HOUR_MS) is new
    assert latest_point(view, "dvol", T, HOUR_MS) == "stale_input"  # 窗口左开：恰好一小时前不算
    assert latest_point(view, "没有", T, HOUR_MS) == "no_data"
    ancient = Point(T - 40 * DAY_MS, T - 40 * DAY_MS, 1.0, None)
    assert latest_point(_asof(dvol=(ancient,)), "dvol", T, HOUR_MS) == "no_data"


def test_grid_point_never_falls_back_to_the_previous_slot() -> None:
    previous = Point(T - HOUR_MS, T - HOUR_MS, 1.0, None)
    assert grid_point(_asof(x=(previous,)), "x", T) == "stale_input"
    exact = Point(T, T, 2.0, None)
    assert grid_point(_asof(x=(previous, exact)), "x", T) is exact


def test_price_needs_the_bar_closing_exactly_at_t() -> None:
    key: tuple[str, str, Tf] = ("binance", "perp", "15m")
    last = make_bar(T - M15, 101.0, tf="15m")
    before = make_bar(T - 2 * M15, 100.0, tf="15m")
    assert price_at(_asof({key: (before, last)}), "binance", "perp", T) == 101.0
    assert price_at(_asof({key: (before,)}), "binance", "perp", T) == "stale_input"
    assert price_at(_asof(), "binance", "perp", T) == "no_data"


def test_price_refuses_a_last_bar_with_missing_minutes() -> None:
    """末根 15m 条缺了收尾的分钟时，它的收盘价其实是几分钟以前的：判缺，不冒充现价。"""
    key: tuple[str, str, Tf] = ("binance", "mark", "15m")
    whole = make_bar(T - 2 * M15, 100.0, tf="15m", coverage=4 / 15)
    cut = make_bar(T - M15, 90.0, tf="15m", coverage=4 / 15)
    assert price_at(_asof({key: (whole, cut)}), "binance", "mark", T) == "low_coverage"
    last = make_bar(T - M15, 101.0, tf="15m")
    assert price_at(_asof({key: (whole, last)}), "binance", "mark", T) == 101.0, "更早的条不影响"


def test_hour_slots_keep_gaps_as_none() -> None:
    bars = tuple(make_bar(T - h * HOUR_MS, 100.0 + h) for h in (4, 2, 1))
    slots = hour_slots(_asof({("binance", "spot", "1h"): bars}), "binance", "spot", T, 4)
    assert [None if b is None else b.close for b in slots] == [104.0, None, 102.0, 101.0]


def test_wilder_atr_matches_a_hand_computed_case() -> None:
    def bar(i: int, high: float, low: float, close: float) -> Bar:
        base = make_bar(i * HOUR_MS, close)
        return dataclasses.replace(base, high=high, low=low, close=close)

    bars = (bar(0, 11, 9, 10), bar(1, 12, 10, 11), bar(2, 15, 11, 14), bar(3, 14, 13, 13))
    # TR = 2, 4, 1；period=2：(2 + 4) / 2 = 3，然后 (3 × 1 + 1) / 2 = 2。
    assert wilder_atr(bars, 2) == pytest.approx(2.0)
    assert wilder_atr(bars[:2], 2) is None
    with pytest.raises(ValueError, match="period"):
        wilder_atr(bars, 0)


def _h4(*offsets: int) -> dict[tuple[str, str, Tf], tuple[Bar, ...]]:
    bars = tuple(make_bar(T - k * TF_MS["4h"], 100.0 + k, tf="4h") for k in offsets)
    return {("binance", "perp", "4h"): bars}


def _atr(reader: AsOf, t_ms: int = T) -> float | str:
    return atr_at(reader, "binance", "perp", "4h", t_ms, period=2, warmup_bars=10)


def test_atr_uses_only_the_last_contiguous_closed_bars() -> None:
    full = _atr(_asof(_h4(5, 4, 3, 2, 1)))
    assert isinstance(full, float)
    # 中间缺一根：只用缺口之后连续的那段（3、2、1），与直接喂这三根相同。
    gap = _atr(_asof(_h4(6, 5, 3, 2, 1)))
    assert gap == _atr(_asof(_h4(3, 2, 1)))
    assert _atr(_asof(_h4(4, 2, 1))) == "low_coverage"
    assert _atr(_asof(_h4(5, 4, 3, 2))) == "stale_input"
    assert _atr(_asof()) == "no_data"


def test_atr_at_a_preview_hour_uses_the_last_closed_higher_bar() -> None:
    reader = AsOf(FakeReader(bar_series=_h4(3, 2, 1)), T + HOUR_MS, strict=True)
    assert _atr(reader, T + HOUR_MS) == _atr(_asof(_h4(3, 2, 1)))
