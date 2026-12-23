"""HL 解析用的小工具：安全数值转换、必填字段、地址归一与日志脱敏。

宽松解析的规则：多出来的字段一律忽略；可空字段缺失或非法就给 None；领域类型里必填的字段缺失或非法
则抛 `ResponseFormatError`，不补 0、不返回半截数据。
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any, Final

from contract import FULL_ADDRESS_PATTERN
from netkit import ResponseFormatError

__all__ = [
    "PCT",
    "as_list",
    "as_mapping",
    "check_address",
    "check_symbol",
    "need_address",
    "need_bool",
    "need_float",
    "need_int",
    "need_non_negative",
    "need_positive",
    "need_str",
    "positive_or_none",
    "redact",
    "to_float",
]

PCT: Final = 100.0
"""小数 → 百分数（0.0000125 → 0.00125%）。"""
_ADDRESS_RE: Final = re.compile(r"0x[0-9a-f]{40}")
_SYMBOL_RE: Final = re.compile(r"[A-Z0-9]{1,20}")
_RAW_CHARS: Final = 60


def to_float(value: object) -> float | None:
    """数字或数字字符串 → 有限浮点数；其余（含 NaN、无穷、布尔）为 None。"""
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def positive_or_none(value: object) -> float | None:
    """大于 0 的数；否则 None（价格这类「0 即没有」的可空字段用）。"""
    number = to_float(value)
    return number if number is not None and number > 0 else None


def as_mapping(value: object, what: str) -> Mapping[str, Any]:
    """断言是 JSON 对象。"""
    if not isinstance(value, dict):
        raise ResponseFormatError(f"{what}: 期望对象，实际是 {type(value).__name__}")
    return value


def as_list(value: object, what: str) -> list[Any]:
    """断言是 JSON 数组。"""
    if not isinstance(value, list):
        raise ResponseFormatError(f"{what}: 期望数组，实际是 {type(value).__name__}")
    return value


def _invalid(key: str, raw: object, why: str) -> ResponseFormatError:
    return ResponseFormatError(f"字段 {key} {why}: {redact(repr(raw)[:_RAW_CHARS])}")


def need_float(row: Mapping[str, Any], key: str) -> float:
    """必填的有限数值。"""
    number = to_float(row.get(key))
    if number is None:
        raise _invalid(key, row.get(key), "缺失或不是数值")
    return number


def need_positive(row: Mapping[str, Any], key: str) -> float:
    """必填且大于 0。"""
    number = need_float(row, key)
    if number <= 0:
        raise _invalid(key, row.get(key), "必须大于 0")
    return number


def need_non_negative(row: Mapping[str, Any], key: str) -> float:
    """必填且不小于 0。"""
    number = need_float(row, key)
    if number < 0:
        raise _invalid(key, row.get(key), "不能为负")
    return number


def need_int(row: Mapping[str, Any], key: str) -> int:
    """必填整数（时刻、编号）。"""
    raw = row.get(key)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise _invalid(key, raw, "缺失或不是整数")
    return raw


def need_str(row: Mapping[str, Any], key: str) -> str:
    """必填的非空字符串，去掉首尾空白。"""
    raw = row.get(key)
    if not isinstance(raw, str) or not raw.strip():
        raise _invalid(key, raw, "缺失或不是字符串")
    return raw.strip()


def need_bool(row: Mapping[str, Any], key: str) -> bool:
    """必填布尔。"""
    raw = row.get(key)
    if not isinstance(raw, bool):
        raise _invalid(key, raw, "缺失或不是布尔")
    return raw


def need_address(value: object, what: str) -> str:
    """接口给的地址，转成小写；不是完整地址算格式错误（消息里不带原文）。"""
    text = value.strip().lower() if isinstance(value, str) else ""
    if not _ADDRESS_RE.fullmatch(text):
        raise ResponseFormatError(f"{what}: 不是合法的地址")
    return text


def check_address(address: str) -> str:
    """调用方传入的地址必须是小写完整地址；不合法是编程错误，抛 `ValueError`（不带原文）。"""
    if not _ADDRESS_RE.fullmatch(address):
        raise ValueError("地址必须是小写的 0x + 40 位十六进制")
    return address


def check_symbol(symbol: str) -> str:
    """调用方传入的币种代号；不合法抛 `ValueError`。"""
    if not _SYMBOL_RE.fullmatch(symbol):
        raise ValueError(f"symbol 必须是大写字母或数字组成的币种代号: {symbol!r}")
    return symbol


def redact(text: str) -> str:
    """把文本里的完整地址换成截断形式：服务端的报错会原样带回请求里的地址，写日志前先过一遍。"""
    return FULL_ADDRESS_PATTERN.sub(lambda m: f"{m.group()[:6]}…{m.group()[-4:]}", text)
