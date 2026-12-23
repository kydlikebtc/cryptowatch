"""common.clock：可注入时钟。"""

import dataclasses
import time

import pytest

from common.clock import Clock, FixedClock, SystemClock


def test_system_clock_returns_current_utc_ms() -> None:
    before = time.time_ns() // 1_000_000
    now = SystemClock().now_ms()
    after = time.time_ns() // 1_000_000
    assert before <= now <= after


def test_fixed_clock_returns_configured_instant() -> None:
    clock = FixedClock(1_700_000_000_000)
    assert clock.now_ms() == 1_700_000_000_000
    assert clock.now_ms() == 1_700_000_000_000


def test_fixed_clock_advanced_returns_new_instance() -> None:
    clock = FixedClock(1_000)
    later = clock.advanced(500)
    assert later.now_ms() == 1_500
    assert clock.now_ms() == 1_000


def test_fixed_clock_is_frozen() -> None:
    clock = FixedClock(1_000)
    with pytest.raises(dataclasses.FrozenInstanceError):
        clock.ms = 2_000  # type: ignore[misc]


def test_fixed_clock_rejects_negative_instant() -> None:
    with pytest.raises(ValueError, match="ms"):
        FixedClock(-1)


def test_both_clocks_satisfy_protocol() -> None:
    assert isinstance(SystemClock(), Clock)
    assert isinstance(FixedClock(0), Clock)
