"""计算器状态的 JSON 编解码（配合 `ChainStore.save_calc_state` / `load_calc_state`）。

`dump_state` 输出规范 JSON（键排序、无空白），同一状态逐字节相同；`load_state` 按字段的类型标注
逐层还原。支持的字段类型：

- `bool` / `int` / `float` / `str` / `Literal` 与它们的 `| None`；
- 嵌套的 frozen dataclass；
- `tuple[X, ...]` 与定长 `tuple[X, Y]`。

**不支持 dict**：需要映射时用 `tuple[tuple[str, X], ...]`，既不可变又有确定的顺序。
"""

from __future__ import annotations

import dataclasses
import json
import types
from typing import Any, Literal, Union, cast, get_args, get_origin, get_type_hints

__all__ = ["dump_state", "load_state"]


def dump_state(state: object) -> str:
    """把状态 dataclass 序列化成规范 JSON；同一状态的输出逐字节相同。

    Raises:
        ValueError: `state` 不是 frozen dataclass 实例、含不支持的类型，或含 NaN / Infinity。
    """
    if isinstance(state, type) or not dataclasses.is_dataclass(state):
        raise ValueError(f"不是状态 dataclass: {type(state).__name__}")
    if not cast("Any", state).__dataclass_params__.frozen:
        raise ValueError(f"{type(state).__name__} 必须是 frozen dataclass")
    try:
        return json.dumps(
            _encode(state), sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False,
        )  # fmt: skip
    except TypeError as exc:
        raise ValueError(f"{type(state).__name__} 含不能序列化的字段: {exc}") from exc


def _encode(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _encode(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, tuple):
        return [_encode(item) for item in value]
    if value is None or isinstance(value, bool | int | float | str):
        return value
    raise TypeError(f"不支持 {type(value).__name__}")


def load_state[T](state_type: type[T], payload: str) -> T:
    """`dump_state` 的逆操作。

    Raises:
        ValueError: JSON 非法、键集合与字段不符、或取值类型对不上（代码升级后的旧状态）。
            调用方应记日志并从零重建，不许带病恢复。
    """
    try:
        data = json.loads(payload)
    except ValueError as exc:
        raise ValueError(f"{state_type.__name__} 的状态不是合法 JSON: {exc}") from exc
    return cast("T", _build(state_type, data))


def _build(cls: type, data: Any) -> Any:
    if not isinstance(data, dict):
        raise ValueError(f"{cls.__name__} 应为 JSON 对象")
    hints = get_type_hints(cls)
    names = {f.name for f in dataclasses.fields(cls)}
    if set(data) != names:
        extra, missing = sorted(set(data) - names), sorted(names - set(data))
        raise ValueError(f"{cls.__name__} 的键不符: 多 {extra}，缺 {missing}")
    return cls(
        **{name: _decode(hints[name], data[name], f"{cls.__name__}.{name}") for name in names}
    )


def _decode(hint: Any, value: Any, where: str) -> Any:
    origin = get_origin(hint)
    if origin in (Union, types.UnionType):
        return _decode_optional(hint, value, where)
    if origin is tuple:
        return _decode_tuple(get_args(hint), value, where)
    if dataclasses.is_dataclass(hint) and isinstance(hint, type):
        return _build(hint, value)
    if origin is Literal:
        if value not in get_args(hint):
            raise ValueError(f"{where} 取值不在允许范围内: {value!r}")
        return value
    return _decode_scalar(hint, value, where)


def _decode_optional(hint: Any, value: Any, where: str) -> Any:
    if value is None:
        return None
    inner = [arg for arg in get_args(hint) if arg is not type(None)]
    if len(inner) != 1:
        raise ValueError(f"{where} 的联合类型只支持 X | None")
    return _decode(inner[0], value, where)


def _decode_tuple(args: tuple[Any, ...], value: Any, where: str) -> tuple[Any, ...]:
    if not isinstance(value, list):
        raise ValueError(f"{where} 应为数组")
    if len(args) == 2 and args[1] is Ellipsis:
        return tuple(_decode(args[0], item, where) for item in value)
    if len(args) != len(value):
        raise ValueError(f"{where} 应有 {len(args)} 项，实有 {len(value)} 项")
    return tuple(_decode(arg, item, where) for arg, item in zip(args, value, strict=True))


def _decode_scalar(hint: Any, value: Any, where: str) -> Any:
    is_bool = isinstance(value, bool)
    if hint is float and isinstance(value, int | float) and not is_bool:
        return float(value)
    if hint in (int, str) and isinstance(value, hint) and not is_bool:
        return value
    if hint is bool and is_bool:
        return value
    raise ValueError(f"{where} 的取值类型不符: 期望 {hint}，实为 {type(value).__name__}")
