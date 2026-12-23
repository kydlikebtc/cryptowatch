"""P2 计算器状态的 JSON 编解码与落库键（配合 `Store.save_calc_state` / `load_calc_state`）。

`dump_state` 输出规范 JSON（键排序、无空白），同一状态逐字节相同；`load_state` 按字段的类型标注
逐层还原 frozen dataclass 与 tuple。键集合对不上（规则 / 代码升级后的旧状态）时抛 `ValueError`，
调用方记日志后从零重建。
"""

from __future__ import annotations

import dataclasses
import json
import types
from typing import Any, Final, Union, cast, get_args, get_origin, get_type_hints

from market.calc.states import (
    STATE_TYPES,
    BreakoutState,
    DivergenceState,
    RangeState,
    TrapState,
    WaveState,
    ZigzagState,
)

__all__ = ["dump_state", "load_state", "state_key"]

_KEY_PREFIX: Final[dict[type, str]] = {
    RangeState: "range",
    BreakoutState: "breakout",
    WaveState: "wave",
    ZigzagState: "zigzag",
    DivergenceState: "divergence",
    TrapState: "traps",
}


def state_key(state_type: type, part: str | None = None) -> str:
    """`Store.save_calc_state` 用的键：`"range:4h"`、`"breakout:1h"`、`"wave"`、`"zigzag:small"`、
    `"divergence"`、`"traps:binance"`。

    Args:
        state_type: `STATE_TYPES` 之一。
        part: 周期（range / breakout）、级别（zigzag）或场所（traps）；wave / divergence 不带。

    Raises:
        ValueError: 类型不在 `STATE_TYPES` 里。
    """
    prefix = _KEY_PREFIX.get(state_type)
    if prefix is None:
        raise ValueError(f"不是可落库的状态类型: {state_type!r}")
    return prefix if part is None else f"{prefix}:{part}"


def dump_state(state: object) -> str:
    """把状态序列化成规范 JSON（键排序、无空白、保留非 ASCII）；同一状态的输出逐字节相同。

    Raises:
        ValueError: `state` 不是 `STATE_TYPES` 里的类型，或含 NaN / Infinity。
    """
    if type(state) not in STATE_TYPES:
        raise ValueError(f"不是可落库的状态类型: {type(state).__name__}")
    data = dataclasses.asdict(cast("Any", state))
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)  # fmt: skip


def _decode(hint: Any, value: Any) -> Any:
    """按类型标注把 JSON 值还原成 dataclass / tuple；标量原样返回。"""
    origin = get_origin(hint)
    if origin in (Union, types.UnionType):
        if value is None:
            return None
        inner = next(arg for arg in get_args(hint) if arg is not type(None))
        return _decode(inner, value)
    if origin is tuple:
        item_hint = get_args(hint)[0]
        return tuple(_decode(item_hint, item) for item in value)
    if dataclasses.is_dataclass(hint) and isinstance(hint, type):
        return _build(hint, value)
    if hint is float and isinstance(value, int) and not isinstance(value, bool):
        return float(value)
    return value


def _build(cls: type, data: Any) -> Any:
    if not isinstance(data, dict):
        raise ValueError(f"{cls.__name__} 应为 JSON 对象")
    hints = get_type_hints(cls)
    names = {f.name for f in dataclasses.fields(cls)}
    if set(data) != names:
        raise ValueError(f"{cls.__name__} 的键不符: 多 {sorted(set(data) - names)}，"
                         f"缺 {sorted(names - set(data))}")  # fmt: skip
    return cls(**{name: _decode(hints[name], data[name]) for name in names})


def load_state[T](state_type: type[T], payload: str) -> T:
    """`dump_state` 的逆操作。

    Raises:
        ValueError: JSON 非法，或键集合与 `state_type` 的字段不符（规则 / 代码升级后的旧状态）。
            调用方应记日志并从零重建，不许带病恢复。
    """
    if state_type not in STATE_TYPES:
        raise ValueError(f"不是可落库的状态类型: {state_type!r}")
    try:
        data = json.loads(payload)
    except ValueError as exc:
        raise ValueError(f"{state_type.__name__} 的状态不是合法 JSON: {exc}") from exc
    try:
        return cast("T", _build(state_type, data))
    except (TypeError, KeyError, StopIteration) as exc:
        raise ValueError(f"{state_type.__name__} 的状态结构不符: {exc}") from exc
