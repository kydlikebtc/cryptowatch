"""与交易所无关的解析小工具：安全数值转换、结构断言、币种代号归一、K 线整理。"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from squeeze.collectors.errors import ResponseFormatError
from squeeze.domain import Kline, OiPoint
from squeeze.renames import current_sym

__all__ = [
    "PCT",
    "as_list",
    "as_mapping",
    "normalize_sym",
    "pct_change",
    "sorted_klines",
    "sorted_oi",
    "to_float",
    "to_int",
]

# 小数 → 百分数的换算系数（0.0001 → 0.01%）。
PCT = 100.0


def to_float(value: object) -> float | None:
    """把交易所返回的数值（多为字符串）转成有限浮点数；空串、非数、NaN、无穷一律返回 None。"""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def to_int(value: object) -> int | None:
    """把毫秒时间戳等整数（可能是数字字符串）转成 int；其余返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value)
    return None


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


def normalize_sym(base: str, multiplier_prefixes: Sequence[str]) -> str:
    """把交易所的 base 币种归一成两所一致的代号（大写）。

    币安对低价币用「1000 倍合约」（1000PEPE、1000000MOG、1MBABYDOGE），OKX 与现货用原名；
    这里剥掉倍数前缀以便双所合并与「是否有现货」判断。前缀后必须紧跟字母才剥，
    所以 1INCH、0G、42 之类本来就以数字开头的币不受影响。改过名的合约（RAYSOL）再换回现货与
    另一所用的代号（RAY），见 `squeeze.renames`。
    """
    sym = base.strip().upper()
    for prefix in multiplier_prefixes:
        rest = sym[len(prefix) :]
        if sym.startswith(prefix) and rest[:1].isalpha():
            return current_sym(rest)
    return current_sym(sym)


def pct_change(current: float, previous: float) -> float | None:
    """涨跌幅百分数；基数不为正时返回 None。"""
    if previous <= 0:
        return None
    return (current / previous - 1.0) * PCT


def sorted_klines(klines: Iterable[Kline]) -> tuple[Kline, ...]:
    """按 `open_ms` 升序、去重（同一开盘时刻保留后出现的一根）。"""
    by_open = {k.open_ms: k for k in klines}
    return tuple(by_open[key] for key in sorted(by_open))


def sorted_oi(points: Iterable[OiPoint]) -> tuple[OiPoint, ...]:
    """按 `ts_ms` 升序、去重。"""
    by_ts = {p.ts_ms: p for p in points}
    return tuple(by_ts[key] for key in sorted(by_ts))
