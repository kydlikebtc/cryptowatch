"""逐行编解码：往返逐位相等，坏行一律 `ExchangeError`（文件是两个服务之间的信任边界）。"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from quant.exchange import (
    ExchangeError,
    MetricLine,
    PanelLine,
    PivotLine,
    decode_bar,
    decode_event,
    decode_metric,
    decode_panel_line,
    decode_pivot,
    decode_point,
    encode_bar,
    encode_event,
    encode_metric,
    encode_panel_line,
    encode_pivot,
    encode_point,
)
from quant.factors.spec import FactorValue
from quant.outcomes import OutcomeEvent
from quant.series import HOUR_MS, Bar, Point

BAR = Bar(0, HOUR_MS, 0.1 + 0.2, 110.0, 0.25, 105.5, 12.345678901234567, 7.0, 5.0, 1.0)
VALUE = FactorValue(
    factor_id="flow.spot_cvd_24h", version=1, ts_ms=4 * HOUR_MS, official=True, raw=1.5, cat=None,
    norm=0.3, coverage=0.98, baseline_n=300, seed_share=0.25, reason=None, as_of_ms=4 * HOUR_MS - 1,
)  # fmt: skip
PANEL = PanelLine("BTC", "p4-f1", "live", VALUE)
EVENT = OutcomeEvent(
    "evt_1", "price_spike", "s2.0.0", "价格异动", -1, "warn", 5 * HOUR_MS, 86_400.5, "replay"
)
PIVOT = PivotLine("mid", "high", 120_000.0, 0, 24 * HOUR_MS)
METRIC = MetricLine("p2.phase", Point(HOUR_MS, HOUR_MS, None, "3"))


def test_bar_round_trips_exactly() -> None:
    line = encode_bar(BAR)
    assert "\n" not in line
    assert json.loads(line) == [0, BAR.open, 110.0, 0.25, 105.5, BAR.vol_base, 7.0, 5.0]
    assert decode_bar(line, "1h") == BAR


def test_bar_without_taker_split_keeps_nulls() -> None:
    bar = Bar(0, HOUR_MS, 1.0, 2.0, 0.5, 1.5, 9.0, None, None, 1.0)
    assert encode_bar(bar).endswith("null,null]")
    assert decode_bar(encode_bar(bar), "1h") == bar


def test_decoded_bar_takes_close_time_from_timeframe() -> None:
    bar = decode_bar("[0,1,2,0.5,1.5,9,null,null]", "4h")
    assert (bar.close_ms, bar.coverage) == (4 * HOUR_MS, 1.0)
    assert isinstance(bar.open, float), "整数写法也还原成浮点数"


@pytest.mark.parametrize(
    "point",
    [
        Point(0, 5, -0.000125, None),
        Point(0, 0, None, "range_low"),
        Point(HOUR_MS, 2 * HOUR_MS, 1e-9, "中文"),
    ],
)
def test_point_round_trips(point: Point) -> None:
    assert decode_point(encode_point(point)) == point


@pytest.mark.parametrize(
    ("item", "encode", "decode"),
    [
        (PANEL, encode_panel_line, decode_panel_line),
        (EVENT, encode_event, decode_event),
        (PIVOT, encode_pivot, decode_pivot),
        (METRIC, encode_metric, decode_metric),
    ],
)
def test_records_round_trip(
    item: Any, encode: Callable[[Any], str], decode: Callable[[str], Any]
) -> None:
    line = encode(item)
    assert "\n" not in line
    assert decode(line) == item


def test_panel_line_is_flat_and_carries_missing_values() -> None:
    missing = FactorValue(
        "options.vrp", 1, HOUR_MS, False, None, None, None, None, 0, 0.0, "no_data", None
    )
    line = encode_panel_line(PanelLine("BTC", "p4-f1", "seed", missing))
    payload = json.loads(line)
    assert (payload["symbol"], payload["origin"]) == ("BTC", "seed")
    assert (payload["raw"], payload["reason"]) == (None, "no_data")
    assert decode_panel_line(line).value == missing


@pytest.mark.parametrize(
    "line",
    [
        "", "not json", "{}", "null", "[0,1,2,0.5,1.5,9,null]", "[0,1,2,0.5,1.5,9,null,null,1]",
        '["0",1,2,0.5,1.5,9,null,null]', "[0.5,1,2,0.5,1.5,9,null,null]",
        "[0,true,2,0.5,1.5,9,null,null]", "[true,1,2,0.5,1.5,9,null,null]",
        "[0,null,2,0.5,1.5,9,null,null]", "[0,1,NaN,0.5,1.5,9,null,null]",
        "[0,1,1e999,0.5,1.5,9,null,null]", "[0,1,Infinity,0.5,1.5,9,null,null]",
        "[0,1,2,0.5,1.5,9,3,null]", "[-1,1,2,0.5,1.5,9,null,null]",
    ],
)  # fmt: skip
def test_bad_bar_lines_are_rejected(line: str) -> None:
    with pytest.raises(ExchangeError):
        decode_bar(line, "1h")


@pytest.mark.parametrize(
    "line",
    [
        "[0,0,null,null]", "[0,0,1]", "[5,0,1,null]", '[0,0,"1",null]', "[0,0,1,2]",
        "[0,0,NaN,null]", '{"ts_ms":0}', "[0,0,1,null",
    ],
)  # fmt: skip
def test_bad_point_lines_are_rejected(line: str) -> None:
    with pytest.raises(ExchangeError):
        decode_point(line)


def _without(line: str, key: str) -> str:
    return json.dumps({k: v for k, v in json.loads(line).items() if k != key})


def _with(line: str, **changes: Any) -> str:
    return json.dumps({**json.loads(line), **changes})


@pytest.mark.parametrize(
    "line",
    [
        _without(encode_event(EVENT), "price"),
        _with(encode_event(EVENT), extra=1),
        _with(encode_event(EVENT), dir=2),
        _with(encode_event(EVENT), dir=True),
        _with(encode_event(EVENT), dir=1.0),
        _with(encode_event(EVENT), ts_ms="5"),
        _with(encode_event(EVENT), ts_ms=True),
        _with(encode_event(EVENT), source="seed"),
        _with(encode_event(EVENT), event_id=""),
        _with(encode_event(EVENT), rule_id=None),
        _with(encode_event(EVENT), price=False),
        '{"event_id":"a","event_id":"b"}',
        "[1]",
    ],
)
def test_bad_event_lines_are_rejected(line: str) -> None:
    with pytest.raises(ExchangeError):
        decode_event(line)


@pytest.mark.parametrize(
    "line",
    [
        _without(encode_pivot(PIVOT), "level"),
        _with(encode_pivot(PIVOT), level="tiny"),
        _with(encode_pivot(PIVOT), kind="top"),
        _with(encode_pivot(PIVOT), price=None),
        _with(encode_pivot(PIVOT), price=-1.0),
        _with(encode_pivot(PIVOT), confirmed_ms=0),
    ],
)
def test_bad_pivot_lines_are_rejected(line: str) -> None:
    with pytest.raises(ExchangeError):
        decode_pivot(line)


@pytest.mark.parametrize(
    "line",
    [
        _without(encode_panel_line(PANEL), "norm"),
        _with(encode_panel_line(PANEL), note="x"),
        _with(encode_panel_line(PANEL), origin="guess"),
        _with(encode_panel_line(PANEL), official=1),
        _with(encode_panel_line(PANEL), norm=1.5),
        _with(encode_panel_line(PANEL), raw=None),
        _with(encode_panel_line(PANEL), reason="because"),
        _with(encode_panel_line(PANEL), version="1"),
    ],
)
def test_bad_panel_lines_are_rejected(line: str) -> None:
    with pytest.raises(ExchangeError):
        decode_panel_line(line)


@pytest.mark.parametrize(
    "line", ['["",0,0,1,null]', "[1,0,0,1,null]", '["p2.x",0,0,null,null]', '["p2.x",0,0,1]']
)
def test_bad_metric_lines_are_rejected(line: str) -> None:
    with pytest.raises(ExchangeError):
        decode_metric(line)


def test_non_finite_numbers_never_leave_the_encoder() -> None:
    """编码时就拦住：否则写出的文件自己都读不回来。"""
    broken = Bar(0, HOUR_MS, float("nan"), 2.0, 0.5, 1.5, 9.0, None, None, 1.0)
    with pytest.raises(ExchangeError):
        encode_bar(broken)


def test_errors_quote_a_bounded_excerpt() -> None:
    with pytest.raises(ExchangeError) as caught:
        decode_event("x" * 10_000)
    assert len(str(caught.value)) < 400
