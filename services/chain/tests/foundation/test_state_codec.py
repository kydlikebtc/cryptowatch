"""计算器状态的编解码。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

import pytest

from chain.calc.state_codec import dump_state, load_state


@dataclass(frozen=True, slots=True)
class Leaf:
    px: float
    side: Literal["long", "short"]
    note: str | None = None


@dataclass(frozen=True, slots=True)
class Root:
    cursor_ms: int
    armed: bool
    leaves: tuple[Leaf, ...]
    pair: tuple[str, float]
    head: Leaf | None
    level: float | None


@dataclass(frozen=True, slots=True)
class Mixed:
    value: int | str


@dataclass
class Mutable:
    value: int


ROOT = Root(5, True, (Leaf(1.5, "long"), Leaf(2.0, "short", "中文")), ("a", 3.0), None, None)


def test_round_trip_is_exact_and_canonical() -> None:
    payload = dump_state(ROOT)
    assert load_state(Root, payload) == ROOT
    assert dump_state(load_state(Root, payload)) == payload
    assert "中文" in payload
    assert payload == json.dumps(json.loads(payload), sort_keys=True, separators=(",", ":"),
                                 ensure_ascii=False)  # fmt: skip


def test_integers_become_floats_where_annotated() -> None:
    raw = json.loads(dump_state(ROOT))
    raw["leaves"][0]["px"] = 7
    restored = load_state(Root, json.dumps(raw))
    assert isinstance(restored.leaves[0].px, float)


def _broken(**changes: Any) -> str:
    return json.dumps({**json.loads(dump_state(ROOT)), **changes})


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ("{", "不是合法 JSON"),
        ("[]", "应为 JSON 对象"),
        (_broken(extra=1), "键不符"),
        ("{}", "键不符"),
        (_broken(cursor_ms="5"), "类型不符"),
        (_broken(cursor_ms=True), "类型不符"),
        (_broken(armed=1), "类型不符"),
        (_broken(level="x"), "类型不符"),
        (_broken(leaves={}), "应为数组"),
        (_broken(pair=["a"]), "应有 2 项"),
        (_broken(head={"px": 1.0, "side": "up", "note": None}), "不在允许范围"),
    ],
)
def test_load_rejects_mismatched_payloads(payload: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        load_state(Root, payload)


def test_unsupported_union_is_rejected() -> None:
    with pytest.raises(ValueError, match="联合类型"):
        load_state(Mixed, '{"value": 1}')


@pytest.mark.parametrize(
    ("state", "message"),
    [
        (Mutable(1), "frozen"),
        ({"a": 1}, "不是状态 dataclass"),
        (Root, "不是状态 dataclass"),
        (Leaf(float("nan"), "long"), "Out of range|NaN|nan"),
        (Leaf([1], "long"), "不能序列化"),  # type: ignore[arg-type]
    ],
)
def test_dump_rejects_unsupported_states(state: object, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        dump_state(state)
