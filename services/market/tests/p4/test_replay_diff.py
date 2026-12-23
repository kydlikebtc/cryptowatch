"""两次回放的逐条对比：配对、字段差异与归因（纯函数）。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from contract import SentinelEvent, sentinel_event_id
from market.domain_p2 import BarAgg
from market.p4._replay_diff import (
    EXPECTED_CAUSES,
    PRICE_FIELDS,
    Difference,
    InputDiff,
    Side,
    compare_bars,
    compare_sides,
)
from quant.exchange import PivotLine
from quant.series import HOUR_MS, Point

from .helpers import SYMBOL, T0

EMPTY = Side((), (), {})
GAP = InputDiff("binance.perp.1h", T0, "missing_minutes", {"minutes": (55, 60)})
VALUE = InputDiff("okx.perp.1h", T0, "bar_values", {"close": (1.0, 2.0)})

FLOW = InputDiff("okx.perp.1h", T0 - HOUR_MS, "flow_source", {"buy_base": (1.0, None)})


def event(key: str = "k", ts_ms: int = T0, **changes: Any) -> SentinelEvent:
    fields: dict[str, Any] = {
        "cat": "structure", "rule_id": "box_breakout", "rule_version": "s1", "dir": 1,
        "severity": "alert", "price": 90_000.0, "title": "t", "lines": ("a",),
        "context": "4H 箱体内", "kv": (("量能", "1.5"),), **changes,
    }  # fmt: skip
    return SentinelEvent(
        id=sentinel_event_id(key, ts_ms), ts_ms=ts_ms, dedup_key=key, **fields
    )  # fmt: skip


def _events(minutes: list[SentinelEvent], long: list[SentinelEvent],
            inputs: tuple[InputDiff, ...] = ()) -> tuple[Difference, ...]:  # fmt: skip
    return compare_sides(Side(tuple(minutes), (), {}), Side(tuple(long), (), {}), inputs)


def test_identical_sides_have_no_difference() -> None:
    pivot = PivotLine("small", "high", 1.0, T0, T0 + HOUR_MS)
    side = Side((event(),), (pivot,), {("p2.x", T0): Point(T0, T0, 1.0, None)})
    assert compare_sides(side, side, (GAP,)) == ()
    assert compare_sides(EMPTY, EMPTY, ()) == ()


def test_value_zone_in_the_context_is_the_expected_difference() -> None:
    (found,) = _events([event(context="4H 箱体内，现价在价值区上方")], [event()])
    assert (found.status, found.cause) == ("changed", "profile")
    assert found.fields == {"context": ("4H 箱体内，现价在价值区上方", "4H 箱体内")}
    assert found.cause in EXPECTED_CAUSES


def test_other_context_changes_are_not_waved_through() -> None:
    (found,) = _events([event(context="4H 向上破位后第 2 小时")], [event()])
    assert found.cause == "unexplained"
    both = _events([event(context="4H 箱体内，现价在价值区内", severity="warn")], [event()])
    assert both[0].cause == "unexplained", "除了上下文还有别的字段不同，不算箱内分布造成的"


def test_one_sided_events_are_listed_each() -> None:
    found = _events([event("a")], [event("b"), event("c")])
    assert [(d.key, d.status) for d in found] == [
        ("a", "only_minutes"), ("b", "only_long"), ("c", "only_long"),
    ]  # fmt: skip


def test_same_event_at_another_time_is_one_moved_difference() -> None:
    late = event("a", T0 + HOUR_MS)
    far = event("a", T0 + 50 * HOUR_MS)
    found = _events([event("a")], [far, late])
    assert [(d.status, d.ts_ms) for d in found] == [
        ("moved", T0), ("only_long", T0 + 50 * HOUR_MS),
    ]  # fmt: skip
    assert found[0].fields == {"ts_ms": (T0, T0 + HOUR_MS)}


@pytest.mark.parametrize(
    ("inputs", "cause"),
    [
        ((), "unexplained"),
        ((GAP,), "missing_minutes"),
        ((VALUE,), "bar_values"),
        ((FLOW,), "flow_source"),
        ((FLOW, VALUE), "bar_values"),
        ((VALUE, GAP), "missing_minutes"),
        ((replace(GAP, ts_ms=T0 + 1),), "unexplained"),
    ],
)
def test_cause_only_looks_at_earlier_input_differences(
    inputs: tuple[InputDiff, ...], cause: str
) -> None:
    (found,) = _events([event()], [], inputs)
    assert found.cause == cause


def test_trap_and_dvol_differences_name_their_source() -> None:
    (trap,) = _events([event(rule_id="new_trap", cat="positioning")], [])
    assert trap.cause == "oi_source"
    left = Side((), (), {("p2.booster.O_dvol_pct", T0): Point(T0, T0, 40.0, None)})
    (dvol,) = compare_sides(left, EMPTY, ())
    assert (dvol.what, dvol.cause, dvol.status) == ("metric", "dvol_source", "only_minutes")


def test_metrics_tolerate_only_rounding_noise() -> None:
    def side(value: float | None, text: str | None = None) -> Side:
        return Side((), (), {("p2.x", T0): Point(T0, T0, value, text)})

    assert compare_sides(side(1.0), side(1.0 + 1e-12), ()) == ()
    (found,) = compare_sides(side(1.0), side(1.001), ())
    assert found.fields == {"value": (1.0, 1.001)}
    (state,) = compare_sides(side(None, "forming"), side(None, "mature"), ())
    assert state.fields == {"text": ("forming", "mature")}


def test_pivots_are_matched_by_extreme() -> None:
    pivot = PivotLine("small", "high", 1.0, T0, T0 + HOUR_MS)
    late = replace(pivot, confirmed_ms=T0 + 2 * HOUR_MS)
    (changed,) = compare_sides(Side((), (pivot,), {}), Side((), (late,), {}), ())
    assert changed.fields == {"confirmed_ms": (pivot.confirmed_ms, late.confirmed_ms)}
    (alone,) = compare_sides(EMPTY, Side((), (pivot,), {}), ())
    assert (alone.what, alone.status, alone.ts_ms) == ("pivot", "only_long", T0 + HOUR_MS)


def _bar(open_ms: int, **changes: Any) -> BarAgg:
    base = BarAgg("binance", "perp", SYMBOL, "1h", open_ms, 1.0, 3.0, 0.5, 2.0, 10.0, 6.0, 4.0, 60)
    return replace(base, **changes)


def test_input_bars_are_compared_one_by_one() -> None:
    minutes = [_bar(T0), _bar(T0 + HOUR_MS, minutes=57, vol_base=9.0), _bar(T0 + 2 * HOUR_MS)]
    long = [
        _bar(T0, vol_base=10.0 + 1e-10), _bar(T0 + HOUR_MS),
        _bar(T0 + 2 * HOUR_MS, close=2.1), _bar(T0 + 3 * HOUR_MS),
    ]  # fmt: skip
    found = compare_bars("s", minutes, long)
    assert [(d.kind, d.ts_ms) for d in found] == [
        ("missing_minutes", T0 + 2 * HOUR_MS), ("bar_values", T0 + 3 * HOUR_MS),
        ("missing_minutes", T0 + 4 * HOUR_MS),
    ]  # fmt: skip
    assert found[0].detail == {"minutes": (57, 60), "vol_base": (9.0, 10.0)}
    assert found[2].detail == {"bar": ("缺", "有")}


def test_flow_only_on_one_side_is_a_source_difference() -> None:
    """有的场所历史 K 线不带主动买卖量：来源就不同，不该算成数值对不上。"""
    without = _bar(T0, buy_base=None, sell_base=None)
    for pair in (([_bar(T0)], [without]), ([without], [_bar(T0)])):
        (found,) = compare_bars("s", *pair)
        assert found.kind == "flow_source"
        assert set(found.detail) == {"buy_base", "sell_base"}
    (mixed,) = compare_bars("s", [_bar(T0)], [replace(without, close=2.1)])
    assert mixed.kind == "bar_values", "除了买卖量还有别的不同，就是数值对不上"
    (both,) = compare_bars("s", [_bar(T0)], [_bar(T0, buy_base=5.0)])
    assert both.kind == "bar_values"


def test_only_the_asked_fields_are_compared() -> None:
    """日 / 周线的量没有计算器用：不比它，免得一条无关差异成了之后一切差异的「原因」。"""
    other = _bar(T0, vol_base=11.0)
    assert compare_bars("s", [_bar(T0)], [other], PRICE_FIELDS) == ()
    assert compare_bars("s", [_bar(T0)], [replace(other, low=0.4)], PRICE_FIELDS)[0].detail == {
        "low": (0.5, 0.4)
    }
