"""解析小工具：安全转换、必填字段、地址脱敏。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from chain.collectors.hl import values
from chain.testing import synthetic_address
from netkit import ResponseFormatError

ADDRESS = synthetic_address(1)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1.5", 1.5),
        (3, 3.0),
        ("-0.0", 0.0),
        ("nan", None),
        ("inf", None),
        (True, None),
        (None, None),
        ("abc", None),
        ([], None),
    ],
)
def test_to_float(raw: object, expected: float | None) -> None:
    assert values.to_float(raw) == expected


def test_positive_or_none_rejects_zero() -> None:
    assert values.positive_or_none("0.0") is None
    assert values.positive_or_none("0.1") == 0.1


@pytest.mark.parametrize(
    ("check", "row"),
    [
        (values.need_float, {}),
        (values.need_positive, {"k": "0"}),
        (values.need_non_negative, {"k": "-1"}),
        (values.need_int, {"k": "12"}),
        (values.need_int, {"k": True}),
        (values.need_str, {"k": "  "}),
        (values.need_bool, {"k": 1}),
    ],
)
def test_required_fields_raise_instead_of_defaulting(
    check: Callable[[Any, str], Any], row: dict[str, Any]
) -> None:
    with pytest.raises(ResponseFormatError, match="字段 k"):
        check(row, "k")


def test_required_fields_pass_through() -> None:
    row = {"f": "1.5", "i": 7, "s": " USDC", "b": False}
    assert values.need_positive(row, "f") == 1.5
    assert values.need_int(row, "i") == 7
    assert values.need_str(row, "s") == "USDC"
    assert values.need_bool(row, "b") is False


def test_containers() -> None:
    with pytest.raises(ResponseFormatError, match="期望对象"):
        values.as_mapping([], "x")
    with pytest.raises(ResponseFormatError, match="期望数组"):
        values.as_list({}, "x")


def test_addresses_are_lowercased_or_rejected_without_leaking() -> None:
    assert values.need_address(ADDRESS.upper().replace("0X", "0x"), "user") == ADDRESS
    with pytest.raises(ResponseFormatError) as bad:
        values.need_address(ADDRESS + "ff", "user")
    assert ADDRESS not in str(bad.value)
    with pytest.raises(ValueError, match="地址必须是") as wrong:
        values.check_address(ADDRESS.upper())
    assert ADDRESS.upper() not in str(wrong.value)


def test_check_symbol() -> None:
    assert values.check_symbol("BTC") == "BTC"
    with pytest.raises(ValueError, match="symbol"):
        values.check_symbol("btc")


def test_redact_keeps_only_the_short_form() -> None:
    text = values.redact(f'bad request: {{"user":"{ADDRESS}"}}')
    assert ADDRESS not in text
    assert f"{ADDRESS[:6]}…{ADDRESS[-4:]}" in text


def test_error_messages_do_not_contain_full_addresses() -> None:
    with pytest.raises(ResponseFormatError) as bad:
        values.need_float({"px": ADDRESS}, "px")
    assert ADDRESS not in str(bad.value)
