"""与交易所无关的解析小工具。"""

from __future__ import annotations

import pytest

from squeeze.collectors.errors import ResponseFormatError
from squeeze.collectors.parsing import (
    as_list,
    as_mapping,
    normalize_sym,
    pct_change,
    to_float,
    to_int,
)

PREFIXES = ("1000000", "1000", "1M")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1.5", 1.5),
        (2, 2.0),
        (0.25, 0.25),
        ("", None),
        (None, None),
        ("abc", None),
        ("nan", None),
        ("inf", None),
        (True, None),
        ([], None),
    ],
)
def test_to_float(raw: object, expected: float | None) -> None:
    assert to_float(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1597026383085", 1597026383085),
        (12, 12),
        ("", None),
        (None, None),
        ("x", None),
        (1.5, None),
    ],
)
def test_to_int(raw: object, expected: int | None) -> None:
    assert to_int(raw) == expected


@pytest.mark.parametrize(
    ("base", "expected"),
    [
        ("BTC", "BTC"),
        ("btc", "BTC"),
        ("1000PEPE", "PEPE"),
        ("1000000MOG", "MOG"),
        ("1MBABYDOGE", "BABYDOGE"),
        ("1000SATS", "SATS"),
        ("1INCH", "1INCH"),
        ("0G", "0G"),
        ("42", "42"),
        ("1000", "1000"),
        ("10001", "10001"),
        # 改过名的合约归到现货与另一所在用的代号
        ("RAYSOL", "RAY"),
        ("luna2", "LUNA"),
        ("DODOX", "DODO"),
        ("1000DODOX", "DODO"),
        # 只认整个代号，长得像的不动
        ("RAY", "RAY"),
        ("LUNC", "LUNC"),
        ("RAYSOLX", "RAYSOLX"),
        ("RESOLV", "RESOLV"),
    ],
)
def test_normalize_sym(base: str, expected: str) -> None:
    assert normalize_sym(base, PREFIXES) == expected


def test_pct_change() -> None:
    assert pct_change(110.0, 100.0) == pytest.approx(10.0)
    assert pct_change(90.0, 100.0) == pytest.approx(-10.0)
    assert pct_change(1.0, 0.0) is None


def test_as_list_and_mapping_reject_wrong_shape() -> None:
    assert as_list([1], "x") == [1]
    assert as_mapping({"a": 1}, "x") == {"a": 1}
    with pytest.raises(ResponseFormatError, match="x"):
        as_list({"a": 1}, "x")
    with pytest.raises(ResponseFormatError, match="y"):
        as_mapping([1], "y")
