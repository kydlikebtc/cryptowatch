"""state_codec：状态 JSON 往返、落库键、坏数据报错（重启恢复与回放核对靠它）。"""

from __future__ import annotations

import dataclasses
import json

import pytest

from market.calc.state_codec import dump_state, load_state, state_key
from market.calc.states import (
    NO_CURSOR,
    STATE_TYPES,
    AtrState,
    BreakoutState,
    DivergenceState,
    RangeState,
    TrapState,
    WaveState,
    ZigzagState,
)

from .p2_factories import T0, full_states


@pytest.mark.parametrize("state", full_states(), ids=lambda s: type(s).__name__)
def test_roundtrip_is_lossless_and_canonical(state: object) -> None:
    payload = dump_state(state)
    restored = load_state(type(state), payload)
    assert restored == state
    assert dump_state(restored) == payload
    assert payload == json.dumps(
        json.loads(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def test_every_state_type_is_covered_and_frozen() -> None:
    assert {type(s) for s in full_states()} == set(STATE_TYPES)
    for state in full_states():
        field = dataclasses.fields(state)[0].name  # type: ignore[arg-type]
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(state, field, None)


def test_empty_states_roundtrip_and_int_becomes_float() -> None:
    empty = RangeState("1h", NO_CURSOR, AtrState(14))
    assert load_state(RangeState, dump_state(empty)) == empty
    # JSON 里的整数还原到 float 字段时仍是 float（否则重新序列化会变样）
    state = load_state(DivergenceState, '{"closed":[],"cursor_ms":5,"cvd":3,"open":[],'
                                        '"timeframe":"1h"}')  # fmt: skip
    assert isinstance(state.cvd, float)
    assert state.cursor_ms == 5


@pytest.mark.parametrize(
    ("state_type", "part", "expected"),
    [
        (RangeState, "4h", "range:4h"),
        (BreakoutState, "1h", "breakout:1h"),
        (WaveState, None, "wave"),
        (ZigzagState, "small", "zigzag:small"),
        (DivergenceState, None, "divergence"),
        (TrapState, "binance", "traps:binance"),
    ],
)
def test_state_keys(state_type: type, part: str | None, expected: str) -> None:
    assert state_key(state_type, part) == expected


def test_non_state_types_are_rejected() -> None:
    with pytest.raises(ValueError, match="不是可落库的状态类型"):
        state_key(AtrState)
    with pytest.raises(ValueError, match="不是可落库的状态类型"):
        dump_state(AtrState(14))
    with pytest.raises(ValueError, match="不是可落库的状态类型"):
        load_state(AtrState, "{}")


def test_nan_is_not_serializable() -> None:
    with pytest.raises(ValueError, match=r"Out of range|not JSON compliant"):
        dump_state(DivergenceState("1h", T0, float("nan")))


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        ("{not json", "不是合法 JSON"),
        ("[]", "应为 JSON 对象"),
        ('{"cursor_ms":1}', "键不符"),
        ('{"cursor_ms":1,"current":null,"history":[],"extra":1}', "键不符"),
        ('{"cursor_ms":1,"current":null,"history":5}', "结构不符"),
        ('{"cursor_ms":1,"current":[1],"history":[]}', "应为 JSON 对象"),
    ],
)
def test_bad_payloads_raise_value_error(payload: str, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        load_state(WaveState, payload)
