"""回放的时刻平移：样例里每个表示时刻的键都要跟着走，时长与次数不动。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from contract import SqueezeBlock
from squeeze.replay import load_fixture_envelopes, restamp

FIXTURES = Path(__file__).parents[3] / "tests" / "fixtures" / "contract"
SHIFT_MS = 7_654_321


def _moments(value: Any, path: str = "") -> dict[str, int]:
    """全部 `*_ms` 键（时长 `duration_ms` / `latency_ms` 除外）及其取值。"""
    if isinstance(value, dict):
        found: dict[str, int] = {}
        for key, item in value.items():
            here = f"{path}.{key}"
            if key.endswith("_ms") and key not in {"duration_ms", "latency_ms"}:
                found |= {here: item} if item is not None else {}
            else:
                found |= _moments(item, here)
        return found
    if isinstance(value, list):
        return {
            k: v for i, item in enumerate(value) for k, v in _moments(item, f"{path}[{i}]").items()
        }
    return {}


def test_every_moment_in_the_squeeze_fixture_is_shifted() -> None:
    envelope = next(e for e in load_fixture_envelopes(FIXTURES) if e.block == "squeeze")
    moved = restamp(envelope, now_ms=envelope.generated_ms + SHIFT_MS)
    before = _moments(envelope.payload.model_dump(mode="json", by_alias=True))
    after = _moments(moved.payload.model_dump(mode="json", by_alias=True))
    assert any(key.endswith("stage_entered_ms") for key in before)
    assert after == {key: ms + SHIFT_MS for key, ms in before.items()}
    assert isinstance(moved.payload, SqueezeBlock)
