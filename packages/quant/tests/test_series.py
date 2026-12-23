"""序列类型与网格小工具。"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime

import pytest

from quant.series import (
    DAY_MS,
    HOUR_MS,
    OFFICIAL_STEP_MS,
    TF_MS,
    Point,
    bucket_open,
    is_hour_grid,
    is_official,
    official_grid,
    official_slot,
)

from .fakes import make_bar


def ms(*parts: int) -> int:
    return int(datetime(*parts, tzinfo=UTC).timestamp() * 1000)  # type: ignore[arg-type, misc]


def test_bar_is_frozen_and_exposes_net_flow() -> None:
    bar = make_bar(0, 100.0, vol=10.0, buy=6.0)
    assert bar.net_base == pytest.approx(2.0)
    assert make_bar(0, 100.0, buy=None).net_base is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        bar.close = 1.0  # type: ignore[misc]


def test_bar_rejects_half_flow_bad_span_and_bad_coverage() -> None:
    bar = make_bar(0, 100.0)
    with pytest.raises(ValueError, match="同时有值"):
        dataclasses.replace(bar, sell_base=None)
    with pytest.raises(ValueError, match="close_ms"):
        dataclasses.replace(bar, close_ms=0)
    with pytest.raises(ValueError, match="coverage"):
        dataclasses.replace(bar, coverage=1.01)


def test_point_needs_a_value_or_text_and_never_time_travels() -> None:
    assert Point(1, 2, None, "none").text == "none"
    assert Point(1, 1, 0.0, None).value == 0.0
    with pytest.raises(ValueError, match="至少一项"):
        Point(1, 2, None, None)
    with pytest.raises(ValueError, match="有限数"):
        Point(1, 2, float("nan"), None)
    with pytest.raises(ValueError, match="avail_ms"):
        Point(2, 1, 1.0, None)


def test_official_grid_is_every_four_hours_utc() -> None:
    assert is_official(ms(2026, 12, 19, 8))
    assert not is_official(ms(2026, 12, 19, 9))
    assert is_hour_grid(ms(2026, 12, 19, 9))
    assert not is_hour_grid(ms(2026, 12, 19, 9, 1))
    start = ms(2026, 12, 19, 8)
    assert list(official_grid(start, start + 8 * HOUR_MS)) == [
        start + OFFICIAL_STEP_MS,
        start + 2 * OFFICIAL_STEP_MS,
    ]
    assert list(official_grid(start - 1, start)) == [start]
    assert list(official_grid(start, start)) == []


@pytest.mark.parametrize(("hour", "slot"), [(0, 0), (3, 0), (4, 4), (9, 8), (23, 20)])
def test_preview_hours_map_to_the_previous_official_slot(hour: int, slot: int) -> None:
    assert official_slot(ms(2026, 12, 19, hour)) == slot


def test_bucket_open_aligns_to_utc_and_weeks_start_on_monday() -> None:
    ts = ms(2026, 12, 19, 10, 37)  # 周六
    assert bucket_open(ts, "15m") == ms(2026, 12, 19, 10, 30)
    assert bucket_open(ts, "4h") == ms(2026, 12, 19, 8)
    assert bucket_open(ts, "1d") == ms(2026, 12, 19)
    assert bucket_open(ts, "1w") == ms(2026, 12, 14)
    assert bucket_open(ms(2026, 12, 14), "1w") == ms(2026, 12, 14)
    assert TF_MS["1w"] == 7 * DAY_MS
