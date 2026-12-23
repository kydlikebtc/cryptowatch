"""`quant.exchange` 的内部零件：严格的 JSON 读写与逐字段校验。

这里只有「一段文本 / 一个值对不对」，不认识任何业务类型；不合格一律抛 `ValueError`，由
`quant.exchange` 统一转成 `ValueError`。
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from typing import Any, Final, NoReturn, get_args

__all__ = [
    "Parsers",
    "cells",
    "direction",
    "dump",
    "finite",
    "flag",
    "integer",
    "millis",
    "one_of",
    "optional",
    "record",
    "text",
]

_EXCERPT_CHARS: Final = 120

Parsers = Mapping[str, Callable[[Any], Any]]
"""键名 → 该键取值的解析函数（不合格时抛 `ValueError`）。"""


def _excerpt(text: str) -> str:
    return text if len(text) <= _EXCERPT_CHARS else f"{text[:_EXCERPT_CHARS]}…"


def _constant(name: str) -> NoReturn:
    raise ValueError(f"不允许 {name}")


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("有重复的键")
    return found


def _load(line: str) -> Any:
    try:
        return json.loads(line, parse_constant=_constant, object_pairs_hook=_pairs)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"不是合法 JSON: {exc}；原文 {_excerpt(line)!r}") from exc


def dump(payload: object) -> str:
    """紧凑的一行 JSON；`NaN` / 无穷大写不出去（否则写出的文件自己都读不回来）。"""
    try:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except ValueError as exc:
        raise ValueError(f"含有不能写进文件的数值: {_excerpt(repr(payload))}") from exc


def cells(line: str, count: int) -> list[Any]:
    """一行 JSON 数组，长度必须正好是 `count`。"""
    payload = _load(line)
    if not isinstance(payload, list) or len(payload) != count:
        raise ValueError(f"应为 {count} 个元素的数组: {_excerpt(line)!r}")
    return payload


def integer(value: Any) -> int:
    """整数（不收布尔值与 `1.0`）。"""
    if type(value) is not int:  # bool 是 int 的子类，不能混进来
        raise ValueError(f"应为整数: {value!r}")
    return value


def millis(value: Any) -> int:
    """毫秒时刻：非负整数。"""
    stamp = integer(value)
    if stamp < 0:
        raise ValueError(f"时刻不能为负: {stamp}")
    return stamp


def finite(value: Any) -> float:
    """有限数；整数写法也收，统一成浮点。"""
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"应为有限数: {value!r}")
    return float(value)


def text(value: Any) -> str:
    """非空字符串。"""
    if not isinstance(value, str) or not value:
        raise ValueError(f"应为非空字符串: {value!r}")
    return value


def flag(value: Any) -> bool:
    """布尔值（不收 0 / 1）。"""
    if not isinstance(value, bool):
        raise ValueError(f"应为布尔值: {value!r}")
    return value


def direction(value: Any) -> int:
    """方向：1 / -1 / 0。"""
    sign = integer(value)
    if sign not in (1, -1, 0):
        raise ValueError(f"方向只能是 1 / -1 / 0: {sign}")
    return sign


def optional[T](parse: Callable[[Any], T]) -> Callable[[Any], T | None]:
    """允许 null 的版本。"""
    return lambda value: None if value is None else parse(value)


def one_of(literal: Any) -> Callable[[Any], str]:
    """取值必须在 `Literal` 类型列出的范围内。"""
    allowed: tuple[str, ...] = get_args(literal)

    def parse(value: Any) -> str:
        if not isinstance(value, str) or value not in allowed:
            raise ValueError(f"取值应为 {allowed} 之一: {value!r}")
        return value

    return parse


def record(line: str, parsers: Parsers) -> dict[str, Any]:
    """一行 JSON 对象 → 逐键校验过的字典；键必须与 `parsers` 完全一致。"""
    payload = _load(line)
    if not isinstance(payload, dict):
        raise ValueError(f"应为 JSON 对象: {_excerpt(line)!r}")
    if payload.keys() != parsers.keys():
        missing, extra = sorted(parsers.keys() - payload), sorted(payload.keys() - parsers)
        raise ValueError(f"键不符: 缺 {missing}，多 {_excerpt(str(extra))}")
    out: dict[str, Any] = {}
    for key, parse in parsers.items():
        try:
            out[key] = parse(payload[key])
        except ValueError as exc:
            raise ValueError(f"{key}: {_excerpt(str(exc))}") from exc
    return out
