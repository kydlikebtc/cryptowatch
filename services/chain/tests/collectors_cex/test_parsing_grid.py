"""取值校验与时间网格。"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from chain.collectors.cex import grid, parsing
from netkit import ResponseFormatError


@pytest.mark.parametrize("bad", ["", "abc", "nan", "inf", None, True, [], {}])
def test_to_float_rejects_non_numbers(bad: object) -> None:
    assert parsing.to_float(bad) is None


@pytest.mark.parametrize(("raw", "value"), [("1.5", 1.5), (2, 2.0), ("-3", -3.0)])
def test_to_float_accepts_numbers(raw: object, value: float) -> None:
    assert parsing.to_float(raw) == value


def test_numeric_guards() -> None:
    assert parsing.need_float("0", "x") == 0
    assert parsing.need_positive("0.1", "x") == 0.1
    assert parsing.need_share("1", "x") == 1
    with pytest.raises(ResponseFormatError, match="x: 期望非负数值"):
        parsing.need_float("-1", "x")
    with pytest.raises(ResponseFormatError, match="x: 期望正数"):
        parsing.need_positive("0", "x")
    with pytest.raises(ResponseFormatError, match="x: 占比"):
        parsing.need_share("1.01", "x")


@pytest.mark.parametrize("bad", ["1.0", "", "-5", "٣", 1.5, True, None])
def test_need_int_is_strict(bad: object) -> None:
    with pytest.raises(ResponseFormatError, match="期望整数"):
        parsing.need_int(bad, "ts")


def test_need_int_accepts_digits() -> None:
    assert parsing.need_int("1798016400000", "ts") == parsing.need_int(1798016400000, "ts")


def test_shapes() -> None:
    assert parsing.as_row([1, 2, 3], 2, "row") == [1, 2, 3]
    with pytest.raises(ResponseFormatError, match="至少 3 列"):
        parsing.as_row([1], 3, "row")
    with pytest.raises(ResponseFormatError, match="期望数组"):
        parsing.as_list({}, "x")
    with pytest.raises(ResponseFormatError, match="期望对象"):
        parsing.as_mapping([], "x")
    with pytest.raises(ResponseFormatError, match="不是合法 JSON"):
        parsing.parse_json_object("pong")
    with pytest.raises(ResponseFormatError, match="期望对象"):
        parsing.parse_json_object("[1]")


def test_data_res() -> None:
    assert grid.data_res("5m") == "5m"
    with pytest.raises(ValueError, match="粒度只支持"):
        grid.data_res("15m")


def test_align_and_rounding() -> None:
    assert grid.floor_to(1_299, 100) == 1_200
    assert (grid.ceil_to(1_201, 100), grid.ceil_to(1_200, 100)) == (1_300, 1_200)
    assert grid.align(101, 300, 100) == (200, 300)
    with pytest.raises(ValueError, match="起点晚于终点"):
        grid.align(2, 1, 100)


def test_page_windows_cover_without_overlap() -> None:
    windows = list(grid.page_windows(0, 1_050, 100, 4))
    assert windows == [(0, 400), (400, 800), (800, 1_050)]
    assert list(grid.page_windows(5, 5, 100, 4)) == []
    with pytest.raises(ValueError, match="page"):
        next(grid.page_windows(0, 1, 1, 0))


@dataclass(frozen=True)
class _P:
    ts_ms: int
    tag: str = ""


def test_finalize_dedupes_sorts_and_clips() -> None:
    points = [_P(300), _P(100, "old"), _P(100, "new"), _P(150), _P(400), _P(0)]
    assert grid.finalize(points, 100, 400, 100) == [_P(100, "new"), _P(300)]
