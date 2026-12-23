"""翻页窗口、K 线解析、费率换算与日度序列的公共规则。"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from quant.series import DAY_MS, HOUR_MS, Bar
from research._settle import settlement_intervals_h
from research.collectors._daily import daily_page
from research.collectors._funding import settled_page
from research.collectors._parse import (
    bars_page,
    make_bar,
    need_float,
    need_int,
    need_list,
    need_map,
)
from research.collectors._window import Window, closed_window, snapshot_window
from research.errors import BackfillError

H = HOUR_MS
T = 1_709_251_200_000


# --- 窗口 -------------------------------------------------------------------


def test_closed_window_never_includes_the_bar_still_open() -> None:
    assert closed_window(T, T + 3 * H + 1, H, 10) == Window(T, T + 3 * H, None)
    assert closed_window(T, T + 3 * H - 1, H, 10) == Window(T, T + 2 * H, None)
    assert closed_window(T, T + H - 1, H, 10) is None


def test_windows_align_start_up_and_split_at_the_page_limit() -> None:
    assert closed_window(T + 1, T + 9 * H, H, 3) == Window(T + H, T + 4 * H, T + 4 * H)
    assert closed_window(T, T + 3 * H, H, 3) == Window(T, T + 3 * H, None)


def test_snapshot_window_keeps_an_instant_that_already_happened() -> None:
    assert snapshot_window(T, T + H + 1, H, 10) == Window(T, T + 2 * H, None)
    assert snapshot_window(T, T + H, H, 10) == Window(T, T + H, None), "右端不含"
    assert snapshot_window(T + 1, T + 1, H, 10) is None


@pytest.mark.parametrize("rows", [1, 3, 7, 50])
def test_paging_covers_every_step_exactly_once(rows: int) -> None:
    seen: list[int] = []
    start: int | None = T
    while start is not None:
        window = closed_window(start, T + 50 * H, H, rows)
        assert window is not None
        seen.extend(range(window.start_ms, window.end_ms, H))
        start = window.next_ms
    assert seen == [T + i * H for i in range(50)]


# --- 解析 -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("call", "bad"),
    [
        (need_float, "abc"),
        (need_float, None),
        (need_float, True),
        (need_float, "nan"),
        (need_float, "inf"),
        (need_int, 1.5),
        (need_int, "1.5"),
        (need_int, True),
        (need_list, {}),
        (need_map, []),
    ],
)
def test_malformed_values_raise_with_context(call: Callable[..., object], bad: object) -> None:
    with pytest.raises(BackfillError, match="what"):
        call(bad, "what")


def test_list_shorter_than_required_raises() -> None:
    with pytest.raises(BackfillError, match="至少 2 项"):
        need_list([1], "what", min_len=2)


def test_bar_splits_volume_and_never_goes_negative() -> None:
    bar = make_bar(T, H, ("10", "12", "9", "11"), "5", "5.0000000001", "x")
    assert bar == Bar(T, T + H, 10, 12, 9, 11, 5, 5.0000000001, 0.0, 1.0)


def test_bar_not_aligned_to_its_period_is_an_error() -> None:
    with pytest.raises(BackfillError, match="对齐"):
        make_bar(T + 1, H, (10, 12, 9, 11), 5, None, "x")


def test_bar_without_taker_volume_is_null_not_zero() -> None:
    bar = make_bar(T, H, (10, 12, 9, 11), 5, None, "x")
    assert bar is not None
    assert bar.buy_base is None
    assert bar.sell_base is None


@pytest.mark.parametrize("ohlc", [(0, 0, 0, 0), (10, 9, 8, 9), (10, 12, 11, 11), (10, 12, -1, 11)])
def test_impossible_prices_are_treated_as_missing(ohlc: tuple[float, ...]) -> None:
    assert make_bar(T, H, ohlc, 1, None, "x") is None


def test_bars_page_sorts_dedupes_and_drops_what_was_not_asked_for() -> None:
    def bar(i: int) -> Bar | None:
        return make_bar(T + i * H, H, (10, 12, 9, 11), 1, None, "x")

    page = bars_page("x", Window(T, T + 3 * H, T + 3 * H), [bar(2), bar(0), None, bar(2), bar(3)])
    assert [b.open_ms for b in page.bars] == [T, T + 2 * H]
    assert page.next_ms == T + 3 * H


# --- 结算间隔 ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("hours", "expected"),
    [
        ([0, 8, 16, 24], (8, 8, 8, 8)),
        ([0, 8, 16, 17, 18], (8, 8, 8, 1, 1)),  # 改成每小时结算
        ([0, 1, 2, 10, 18], (1, 1, 1, 8, 8)),  # 改回 8 小时
        ([0, 1, 2, 4, 5], (1, 1, 1, 1, 1)),  # 少一条，间隔翻倍但不采信
        ([0, 8, 24, 32], (8, 8, 8, 8)),  # 16 小时不是合法间隔
        ([0, 8, 16, 17], (8, 8, 8, None)),  # 末尾不一致，等下一条
        ([0], (None,)),
        ([], ()),
    ],
)
def test_interval_is_inferred_from_neighbours(hours: list[int], expected: object) -> None:
    assert settlement_intervals_h([T + h * H for h in hours]) == expected


def test_interval_tolerates_late_settlements() -> None:
    late = [T, T + H + 24 * 60_000, T + 2 * H, T + 3 * H + 45]
    assert settlement_intervals_h(late) == (1, 1, 1, 1)


# --- 费率换算 ---------------------------------------------------------------


def test_rates_become_eight_hour_percent_and_lookback_is_not_emitted() -> None:
    settled = [(T + i * H + 45, 0.0001) for i in range(-3, 3)]
    page = settled_page("x", settled, start_ms=T, end_ms=T + 3 * H, known_until_ms=T + 3 * H)
    assert [p.ts_ms for p in page.points] == [T, T + H, T + 2 * H]
    assert all(p.avail_ms == p.ts_ms for p in page.points)
    assert [p.value for p in page.points] == [pytest.approx(0.08)] * 3
    assert page.next_ms is None


def test_ambiguous_last_record_is_retried_by_the_next_page() -> None:
    settled = [(T - 8 * H, 0.0), (T, 0.0), (T + 8 * H, 0.0), (T + 9 * H, 0.0)]
    more = settled_page("x", settled, start_ms=T, end_ms=T + 99 * H, known_until_ms=T + 9 * H + 1)
    assert [p.ts_ms for p in more.points] == [T, T + 8 * H]
    assert more.next_ms == T + 9 * H, "下一页必须从分不清的那条重新取"
    last = settled_page("x", settled, start_ms=T, end_ms=T + 10 * H, known_until_ms=T + 10 * H)
    assert [p.ts_ms for p in last.points] == [T, T + 8 * H]
    assert last.next_ms is None


def test_paging_always_advances_even_if_the_first_record_is_ambiguous() -> None:
    page = settled_page("x", [(T, 0.0)], start_ms=T, end_ms=T + 99 * H, known_until_ms=T + 1)
    assert page.points == ()
    assert page.next_ms == T + 1


def test_records_beyond_the_requested_end_are_not_emitted() -> None:
    settled = [(T + i * H, 0.0) for i in range(5)]
    page = settled_page("x", settled, start_ms=T, end_ms=T + 2 * H, known_until_ms=T + 9 * H)
    assert [p.ts_ms for p in page.points] == [T, T + H]


# --- 日度 -------------------------------------------------------------------


def test_daily_values_wait_until_they_are_published() -> None:
    values = {T + i * DAY_MS: float(i + 1) for i in range(3)}
    end = T + 2 * DAY_MS + 6 * H
    page = daily_page(values, start_ms=T, end_ms=end, delay_ms=6 * H)
    assert [(p.ts_ms, p.avail_ms) for p in page.points] == [
        (T, T + DAY_MS + 6 * H),
        (T + DAY_MS, T + 2 * DAY_MS + 6 * H),
    ]
    earlier = daily_page(values, start_ms=T, end_ms=end - 1, delay_ms=6 * H)
    assert len(earlier.points) == 1
