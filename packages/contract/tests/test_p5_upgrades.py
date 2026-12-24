"""P5 契约升级：旧版 payload 仍能读、新键取「不知道」的默认值；旧信封在信封层被拒收。"""

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from contract import (
    BLOCK_SPECS,
    ContentHashMismatchError,
    DerivativesBlock,
    EnvelopeValidationError,
    LadderBlock,
    OiRow,
    SentinelsBlock,
    SentinelStatsBlock,
    SignalRow,
    SignalRules,
    SqueezeBlock,
    SqueezeCandidate,
    content_hash,
    parse_envelope,
)

UPGRADES = {
    "sentinels": ("1.0", "1.1"),
    "chain_sentinels": ("1.0", "1.1"),
    "ladder": ("1.1", "1.2"),
    "chain_ladder": ("1.0", "1.1"),
    "derivatives": ("1.0", "1.2"),
    "squeeze": ("1.0", "1.2"),
}
"""块 → （P5 之前的版本，现行版本）；derivatives 与 squeeze 在 P6 又升了一版。"""

NEW_KEYS: dict[type[BaseModel], dict[str, Any]] = {
    SentinelsBlock: {"important": (), "important_n_24h": None},
    LadderBlock: {"rule_version": None},
    OiRow: {"missing_venues": ()},
    DerivativesBlock: {"flow_windows": ()},
    SqueezeCandidate: {"trigger_hits": (), "stage_entered_ms": None},
    SignalRow: {"prev_stage_code": None, "given_up_h": ()},
    SignalRules: {"repeat_in_stage": True, "stage_gap_min": 0, "perf_periods_d": ()},
    SqueezeBlock: {"stage_perf": ()},
}
"""P5 新增的键与它们的默认值：默认值就是「旧快照不知道」。"""

LATER_KEYS = {
    "derivatives": frozenset({"wall_covered_pct"}),
    "squeeze": frozenset(
        {
            "missing_factors", "price_diff_pct", "max_price_diff_pct", "btc_ret_pct",
            "peers_ret_pct", "unpaired",
        }
    ),
}  # fmt: skip
"""P6 在这两个块上又新增的键（见 test_p6_upgrades）：比对旧 payload 时一并去掉。"""


def _legacy(fixtures_dir: Path, block: str) -> dict[str, Any]:
    path = fixtures_dir / "legacy" / f"{block}-{UPGRADES[block][0]}.envelope.json"
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def _strip(value: Any, names: frozenset[str]) -> Any:
    """去掉指定的键（任意深度）。"""
    if isinstance(value, dict):
        return {k: _strip(v, names) for k, v in value.items() if k not in names}
    if isinstance(value, list):
        return [_strip(item, names) for item in value]
    return value


def _new_names(block: str) -> frozenset[str]:
    """一个块的 payload 里可能出现的 P5 及之后的新键；rule_version 只在 ladder 里算新键。"""
    groups: dict[str, tuple[type[BaseModel], ...]] = {
        "sentinels": (SentinelsBlock,),
        "chain_sentinels": (SentinelsBlock,),
        "ladder": (LadderBlock,),
        "chain_ladder": (LadderBlock,),
        "derivatives": (OiRow, DerivativesBlock),
        "squeeze": (SqueezeCandidate, SignalRow, SignalRules, SqueezeBlock),
    }
    names = frozenset(name for model in groups[block] for name in NEW_KEYS[model])
    return names | LATER_KEYS.get(block, frozenset())


@pytest.mark.parametrize("model", list(NEW_KEYS), ids=lambda m: m.__name__)
def test_new_keys_default_to_unknown(model: type[BaseModel]) -> None:
    for name, default in NEW_KEYS[model].items():
        field = model.model_fields[name]
        assert not field.is_required(), f"{name} 必须带默认值，旧快照才能读"
        assert field.default == default, name


@pytest.mark.parametrize("block", list(UPGRADES))
def test_registered_versions(block: str) -> None:
    old, new = UPGRADES[block]
    assert BLOCK_SPECS[block].schema_version == f"{block}-{new}"
    assert old != new


@pytest.mark.parametrize("block", list(UPGRADES))
def test_old_payload_still_validates(block: str, fixtures_dir: Path) -> None:
    """旧夹具原样通过现行模型；去掉新键后与旧 payload 逐字段相同、哈希也相同。"""
    raw = _legacy(fixtures_dir, block)
    names = _new_names(block)
    assert raw["schema_version"] == f"{block}-{UPGRADES[block][0]}"
    assert _strip(raw["payload"], names) == raw["payload"], "旧夹具里不该有新键"
    model = BLOCK_SPECS[block].payload_type.model_validate(raw["payload"])
    dumped = _strip(model.model_dump(mode="json", by_alias=True), names)
    assert dumped == raw["payload"]
    assert content_hash(dumped) == raw["content_hash"]


@pytest.mark.parametrize("block", list(UPGRADES))
def test_old_envelopes_are_refused_at_the_envelope_layer(block: str, fixtures_dir: Path) -> None:
    """兼容只到 payload 这一层：中继与计算节点要同批升级；只改版本号也过不了哈希。"""
    old, new = UPGRADES[block]
    raw = _legacy(fixtures_dir, block)
    with pytest.raises(EnvelopeValidationError, match=rf"{block}-{new}.*{block}-{old}"):
        parse_envelope(block, raw)
    with pytest.raises(ContentHashMismatchError):
        parse_envelope(block, {**raw, "schema_version": f"{block}-{new}"})


def test_old_snapshots_are_distinguishable_from_none(fixtures_dir: Path) -> None:
    """旧快照给「不知道」，不给 0：前端据此不显示「重要 0 条」这类话。"""
    sentinels = SentinelsBlock.model_validate(_legacy(fixtures_dir, "sentinels")["payload"])
    assert any(e.severity != "info" for e in sentinels.events)
    assert (sentinels.important, sentinels.important_n_24h) == ((), None)
    squeeze = SqueezeBlock.model_validate(_legacy(fixtures_dir, "squeeze")["payload"])
    assert any(c.triggers for c in squeeze.candidates)
    assert all(c.trigger_hits == () for c in squeeze.candidates)
    assert squeeze.rules.signals.repeat_in_stage is True


def test_chain_sentinel_stats_is_its_own_block() -> None:
    """chain 的事后表现单独成块：同一个块由两个进程发布会互相覆盖。"""
    ours, market = BLOCK_SPECS["chain_sentinel_stats"], BLOCK_SPECS["sentinel_stats"]
    assert (ours.schema_version, ours.default_cadence_s) == ("chain_sentinel_stats-1.1", 900)
    assert ours.payload_type is market.payload_type is SentinelStatsBlock
