"""alt 采集器共用的解析小工具：安全数值转换、结构断言、标的代号校验。"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any, Final

from netkit import ResponseFormatError

__all__ = ["PCT", "as_list", "as_mapping", "check_symbol", "non_negative", "positive", "to_float"]

# 小数 → 百分数的换算系数（0.0000125 → 0.00125%）。
PCT: Final = 100.0
_SYMBOL_RE: Final = re.compile(r"[A-Z0-9]{1,20}")


def to_float(value: object) -> float | None:
    """把接口返回的数值（数字或数字字符串）转成有限浮点数；其余（含 NaN、无穷、布尔）为 None。"""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def positive(value: object) -> float | None:
    """有限且大于 0 的数；否则 None（价格、波动率这类「0 即没有」的字段用）。"""
    number = to_float(value)
    return number if number is not None and number > 0 else None


def non_negative(value: object) -> float | None:
    """有限且不小于 0 的数；否则 None（数量、金额用）。"""
    number = to_float(value)
    return number if number is not None and number >= 0 else None


def as_list(value: object, what: str) -> list[Any]:
    """断言 `value` 是 JSON 数组。"""
    if not isinstance(value, list):
        raise ResponseFormatError(f"{what}: 期望数组，实际是 {type(value).__name__}")
    return value


def as_mapping(value: object, what: str) -> Mapping[str, Any]:
    """断言 `value` 是 JSON 对象。"""
    if not isinstance(value, dict):
        raise ResponseFormatError(f"{what}: 期望对象，实际是 {type(value).__name__}")
    return value


def check_symbol(symbol: str) -> str:
    """校验 base 币种代号（大写字母与数字）；不合法是调用方的编程错误，抛 `ValueError`。"""
    if not _SYMBOL_RE.fullmatch(symbol):
        raise ValueError(f"symbol 必须是大写字母或数字组成的 base 币种代号: {symbol!r}")
    return symbol
