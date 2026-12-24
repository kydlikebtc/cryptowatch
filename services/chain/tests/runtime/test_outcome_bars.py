"""事后表现用的 15 分钟条：对齐、覆盖率、按日缓存、看不到窗口之外的数据。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from chain.runtime.outcome_bars import OutcomeBars
from chain.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS
from chain.testing import FakeMarketReader, ManualClock

from .outcome_rig import T0, ramp

QUARTER = 15 * MINUTE_MS


def reader(end_ms: int, *, start_ms: int = T0, minutes: int = 48 * 60) -> OutcomeBars:
    market = FakeMarketReader(ManualClock(T0), bars=ramp(start_ms, minutes))
    return OutcomeBars(market, "BTC", end_ms, min_coverage=0.9)


def test_quarters_are_aligned_and_folded_from_minutes() -> None:
    first, *rest = reader(T0 + HOUR_MS).window(T0, 1)
    assert (first.open_ms, first.close_ms) == (T0, T0 + QUARTER)
    assert (first.open, first.close) == (97_000.0, 97_014.0)
    assert (first.high, first.low, first.vol_base) == (97_024.0, 96_990.0, 150.0)
    assert first.coverage == 1
    assert [bar.open_ms for bar in rest] == [T0 + i * QUARTER for i in (1, 2, 3)]


def test_a_window_across_midnight_joins_both_days() -> None:
    start = T0 + DAY_MS - 2 * HOUR_MS
    bars = reader(T0 + 2 * DAY_MS).window(start, 4)
    assert [bar.open_ms for bar in bars] == [start + i * QUARTER for i in range(16)]


def test_a_window_that_has_not_finished_is_refused() -> None:
    with pytest.raises(ValueError, match="还没走完"):
        reader(T0 + HOUR_MS - 1).window(T0, 1)


def test_quarters_still_in_progress_are_not_returned() -> None:
    """数据只到 00:50：00:45 那根还没收盘。"""
    bars = reader(T0 + 50 * MINUTE_MS)
    assert [bar.open_ms for bar in bars.day(T0 // DAY_MS)] == [T0, T0 + QUARTER, T0 + 2 * QUARTER]


def test_each_day_is_read_once() -> None:
    market = FakeMarketReader(ManualClock(T0), bars=ramp(T0, 24 * 60))
    bars = OutcomeBars(market, "BTC", T0 + DAY_MS, min_coverage=0.9)
    before = bars.window(T0, 4)
    market.bars = ()
    assert bars.window(T0, 4) == before
    assert len(bars.window(T0 + HOUR_MS, 4)) == 16


def test_first_open_only_looks_a_quarter_ahead() -> None:
    minutes = ramp(T0 + 28 * MINUTE_MS, 60)
    market = FakeMarketReader(
        ManualClock(T0), bars=(replace(minutes[0], open=1.5), *minutes[1:])
    )  # fmt: skip
    bars = OutcomeBars(market, "BTC", T0 + 2 * HOUR_MS, min_coverage=0.9)
    assert bars.first_open(T0 + 14 * MINUTE_MS) == 1.5
    assert bars.first_open(T0 + 13 * MINUTE_MS) is None, "断流更久才恢复的价格已经不是触发价"
