"""AsOf：越界抛错 / 钳制、截断不变、投毒不变、读取器漏出未来数据时报错。"""

from __future__ import annotations

import dataclasses

import pytest

from quant.asof import AsOf, LookaheadError
from quant.series import HOUR_MS, Bar, Point, SeriesReader, Tf

from .fakes import FakeReader, make_bar

KEY: tuple[str, str, Tf] = ("binance", "perp", "1h")
T = 100 * HOUR_MS
BARS = tuple(make_bar(h * HOUR_MS, 100.0 + h) for h in range(120))
POINTS = tuple(Point(h * HOUR_MS, h * HOUR_MS + 60_000, float(h), None) for h in range(120))


@pytest.fixture
def reader() -> FakeReader:
    return FakeReader(bar_series={KEY: BARS}, point_series={"dvol": POINTS})


def test_window_is_left_open_right_closed_on_availability(reader: FakeReader) -> None:
    view = AsOf(reader, T, strict=True)
    bars = view.bars(*KEY, T - 3 * HOUR_MS, T)
    assert [b.close_ms for b in bars] == [T - 2 * HOUR_MS, T - HOUR_MS, T]
    points = view.points("dvol", T - 2 * HOUR_MS, T)
    # 点在整点后 1 分钟才可得：正好落在 T 的那个点此刻还看不到。
    assert [p.ts_ms for p in points] == [T - 2 * HOUR_MS, T - HOUR_MS]


def test_strict_mode_raises_on_any_request_past_the_cutoff(reader: FakeReader) -> None:
    view = AsOf(reader, T, strict=True)
    assert view.strict
    with pytest.raises(LookaheadError, match="晚于截止时刻"):
        view.bars(*KEY, T - HOUR_MS, T + 1)
    with pytest.raises(LookaheadError, match="points:dvol"):
        view.points("dvol", 0, T + 1)


def test_lenient_mode_clamps_to_the_cutoff(reader: FakeReader) -> None:
    view = AsOf(reader, T, strict=False)
    assert view.bars(*KEY, T - 2 * HOUR_MS, T + 50 * HOUR_MS) == view.bars(*KEY, T - 2 * HOUR_MS, T)
    assert view.points("dvol", T, T + 50 * HOUR_MS) == ()
    assert view.bars(*KEY, T + HOUR_MS, T + 2 * HOUR_MS) == ()


def test_empty_or_inverted_window_returns_nothing(reader: FakeReader) -> None:
    view = AsOf(reader, T, strict=True)
    assert view.bars(*KEY, T, T) == ()
    assert view.points("dvol", T, T - 1) == ()
    assert view.points("不存在", 0, T) == ()


def test_view_is_itself_a_reader_and_nests(reader: FakeReader) -> None:
    outer: SeriesReader = AsOf(reader, T, strict=False)
    inner = AsOf(outer, T - 10 * HOUR_MS, strict=True)
    assert (inner.symbol, inner.asof_ms) == ("BTC", T - 10 * HOUR_MS)
    assert inner.bars(*KEY, T - 11 * HOUR_MS, T - 10 * HOUR_MS)[-1].close_ms == T - 10 * HOUR_MS


def test_truncated_and_poisoned_history_look_identical(reader: FakeReader) -> None:
    """截断到 T 与在 T 之后投毒，AsOf(T) 看到的完全一样。"""
    poison = tuple(
        dataclasses.replace(b, close=1e9, high=1e9) if b.close_ms > T else b for b in BARS
    )
    truncated = tuple(b for b in BARS if b.close_ms <= T)
    views = [
        AsOf(dataclasses.replace(reader, bar_series={KEY: series}), T, strict=True)
        for series in (BARS, poison, truncated)
    ]
    windows = [v.bars(*KEY, 0, T) for v in views]
    assert windows[0] == windows[1] == windows[2]


class _LeakyReader:
    """实现有错的读取器：无视窗口，总是多返回一项未来数据。"""

    symbol = "BTC"

    def bars(self, venue: str, market: str, tf: Tf, start_ms: int, end_ms: int) -> tuple[Bar, ...]:
        return (make_bar(end_ms, 1.0),)

    def points(self, metric: str, start_ms: int, end_ms: int) -> tuple[Point, ...]:
        return (Point(end_ms + 1, end_ms + 1, 1.0, None),)


@pytest.mark.parametrize("strict", [True, False])
def test_a_reader_that_leaks_future_data_is_caught(strict: bool) -> None:
    view = AsOf(_LeakyReader(), T, strict=strict)
    with pytest.raises(LookaheadError, match="读取器返回了"):
        view.bars(*KEY, 0, T)
    with pytest.raises(LookaheadError, match="读取器返回了"):
        view.points("dvol", 0, T)


def test_negative_cutoff_is_rejected(reader: FakeReader) -> None:
    with pytest.raises(ValueError, match="asof_ms"):
        AsOf(reader, -1, strict=True)
