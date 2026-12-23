"""按时刻取最近点：容差边界、并列时取较早的一个。"""

from __future__ import annotations

import pytest

from market.calc._lookup import nearest, pct_change


def _ts(value: int) -> int:
    return value


def test_nearest_picks_the_closest_point() -> None:
    assert nearest([10, 20, 31], 22, 5, _ts) == 20
    assert nearest([10, 20, 31], 27, 5, _ts) == 31
    assert nearest([10, 20, 31], 5, 5, _ts) == 10
    assert nearest([10, 20, 31], 36, 5, _ts) == 31


def test_nearest_tie_prefers_the_earlier_point() -> None:
    assert nearest([10, 20], 15, 5, _ts) == 10


@pytest.mark.parametrize(("tolerance", "expected"), [(5, 10), (4.999, None), (0, None)])
def test_nearest_tolerance_is_inclusive(tolerance: float, expected: int | None) -> None:
    assert nearest([10], 15, tolerance, _ts) == expected


def test_nearest_on_empty_sequence() -> None:
    assert nearest([], 15, 100, _ts) is None


@pytest.mark.parametrize(
    ("current", "past", "expected"),
    [(110.0, 100.0, 10.0), (90.0, 100.0, -10.0), (1.0, 0.0, None), (1.0, -2.0, None)],
)
def test_pct_change(current: float, past: float, expected: float | None) -> None:
    result = pct_change(current, past)
    assert result == (pytest.approx(expected) if expected is not None else None)
