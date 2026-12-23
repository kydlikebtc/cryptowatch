"""规则共用的写法：严重度升降、方向、数量、时长。"""

from __future__ import annotations

import pytest

from contract import Severity
from market.sentinel.rules._shared import (
    DAY_MS,
    HOUR_MS,
    MINUTE_MS,
    dir_label,
    dir_slug,
    fmt_age,
    fmt_elapsed,
    fmt_qty,
    fmt_size,
    fmt_span,
    fmt_z,
    raise_severity,
    sign,
)


@pytest.mark.parametrize(
    ("severity", "steps", "expected"),
    [
        ("info", 1, "warn"),
        ("warn", 1, "alert"),
        ("alert", 1, "alert"),  # 到头为止
        ("info", 2, "alert"),
        ("alert", -1, "warn"),
        ("info", -1, "info"),
        ("warn", 0, "warn"),
    ],
)
def test_raise_severity_saturates(severity: Severity, steps: int, expected: Severity) -> None:
    assert raise_severity(severity, steps) == expected


def test_direction_helpers() -> None:
    assert [sign(v) for v in (2.5, -0.1, 0.0)] == [1, -1, 0]
    assert [dir_slug(d) for d in (1, -1)] == ["up", "down"]
    assert [dir_label(d) for d in (1, -1, 0)] == ["向上", "向下", "无"]


def test_quantities_keep_decimals_only_when_small() -> None:
    assert fmt_qty(1_850.0, "BTC") == "+1,850 BTC"
    assert fmt_qty(-12.5, "BTC") == "-12.50 BTC"
    assert fmt_qty(0.0, "ETH") == "+0.00 ETH"
    assert fmt_size(11_500.0, "BTC") == "11,500 BTC"
    assert fmt_size(12.5, "BTC") == "12.50 BTC"
    assert fmt_z(2.714) == "+2.71"
    assert fmt_z(-0.4) == "-0.40"
    assert fmt_span(96_000.0, 98_000.0) == "96,000 – 98,000"


@pytest.mark.parametrize(
    ("hours", "expected"),
    [(6.0, "6 小时"), (0.5, "0.5 小时"), (0.04, "不足 0.1 小时"), (0.0, "不足 0.1 小时"),
     (-1.0, "不足 0.1 小时"), (26.04, "26 小时")],
)  # fmt: skip
def test_elapsed_hours_never_read_as_zero(hours: float, expected: str) -> None:
    assert fmt_elapsed(hours) == expected


@pytest.mark.parametrize(
    ("length_ms", "expected"),
    [(20 * HOUR_MS, "20 小时"), (47 * HOUR_MS, "47 小时"), (48 * HOUR_MS, "2.0 天"),
     (200 * HOUR_MS, "8.3 天"), (-5 * MINUTE_MS, "0 小时"), (DAY_MS, "24 小时")],
)  # fmt: skip
def test_age_switches_to_days_after_two_days(length_ms: int, expected: str) -> None:
    assert fmt_age(length_ms) == expected
