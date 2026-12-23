"""各所响应的取值小工具：数值、整数、数组与对象断言。

约定：结构或数值与官方文档不符一律抛 `ResponseFormatError`，不返回半截数据。
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import Any, Final

from netkit import ResponseFormatError

__all__ = [
    "as_list",
    "as_mapping",
    "as_row",
    "need_float",
    "need_int",
    "need_positive",
    "need_share",
    "parse_json_object",
    "to_float",
]

_SNIPPET: Final = 80


def to_float(value: object) -> float | None:
    """有限浮点数（交易所多以字符串给出）；空串、非数、NaN、无穷返回 None。"""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def need_float(value: object, what: str) -> float:
    """必须是非负的有限数值（本模块读的数量、比值都不会为负）。"""
    number = to_float(value)
    if number is None or number < 0:
        raise ResponseFormatError(f"{what}: 期望非负数值，实际是 {value!r}")
    return number


def need_positive(value: object, what: str) -> float:
    """必须是正的有限数值（价格、面值、持仓量）。"""
    number = need_float(value, what)
    if number <= 0:
        raise ResponseFormatError(f"{what}: 期望正数，实际是 {value!r}")
    return number


def need_share(value: object, what: str) -> float:
    """必须是 0–1 之间的占比。"""
    share = need_float(value, what)
    if share > 1:
        raise ResponseFormatError(f"{what}: 占比应在 0–1，实际是 {value!r}")
    return share


def need_int(value: object, what: str) -> int:
    """必须是整数或数字字符串（毫秒时间戳、序号）。"""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value)
    raise ResponseFormatError(f"{what}: 期望整数，实际是 {value!r}")


def as_list(value: object, what: str) -> list[Any]:
    """断言是 JSON 数组。"""
    if not isinstance(value, list):
        raise ResponseFormatError(f"{what}: 期望数组，实际是 {type(value).__name__}")
    return value


def as_mapping(value: object, what: str) -> Mapping[str, Any]:
    """断言是 JSON 对象。"""
    if not isinstance(value, dict):
        raise ResponseFormatError(f"{what}: 期望对象，实际是 {type(value).__name__}")
    return value


def as_row(value: object, width: int, what: str) -> list[Any]:
    """断言是至少 `width` 列的数组行（OKX 的统计接口、K 线都是这种形状）。"""
    row = as_list(value, what)
    if len(row) < width:
        raise ResponseFormatError(f"{what}: 期望至少 {width} 列，实际是 {len(row)} 列")
    return row


def parse_json_object(text: str) -> Mapping[str, Any]:
    """WS 报文必须是 JSON 对象。"""
    try:
        body = json.loads(text)
    except ValueError as exc:
        raise ResponseFormatError(f"不是合法 JSON: {text[:_SNIPPET]!r}") from exc
    return as_mapping(body, f"报文 {text[:_SNIPPET]!r}")
