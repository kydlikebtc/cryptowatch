"""P6 契约升级：旧版 payload 仍能读、新键取「不知道」的默认值；旧信封在信封层被拒收。"""

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from contract import (
    BLOCK_SPECS,
    BaselineRow,
    Breakout,
    ContentHashMismatchError,
    DualRow,
    DualRules,
    EnvelopeValidationError,
    FactorRow,
    HlPositionsBlock,
    LiqCalibration,
    Outcome,
    PanoramaBlock,
    PanoramaView,
    PivotPoint,
    RangeInfo,
    ScoreBlock,
    ScoreView,
    SentinelStatsBlock,
    SpotRow,
    SqueezeBlock,
    SqueezeCandidate,
    StagePerf,
    SweptBand,
    TagGroup,
    content_hash,
    parse_envelope,
)

UPGRADES = {
    "range": ("1.0", "1.1"),
    "pivots": ("1.1", "1.2"),
    "derivatives": ("1.1", "1.2"),
    "panorama": ("1.0", "1.1"),
    "hl_positions": ("1.0", "1.1"),
    "liq_est": ("1.0", "1.1"),
    "squeeze": ("1.1", "1.2"),
    "score": ("1.0", "1.1"),
    "sentinel_stats": ("1.0", "1.1"),
    "chain_sentinel_stats": ("1.0", "1.1"),
}
"""块 → （旧版本，现行版本），与 P6 规格第 1 节的表一致。"""

TAG_GROUP_KEYS = (
    "long_n", "short_n", "long_avg_px", "short_avg_px", "long_upnl_usd_m", "short_upnl_usd_m",
    "long_win_pct", "short_win_pct", "flow_1h", "flow_24h",
)  # fmt: skip

NEW_KEYS: dict[type[BaseModel], dict[str, Any]] = {
    Breakout: {"tp1_on_break_bar": None},
    RangeInfo: {"prior_breakout": None},
    PivotPoint: {"context": None},
    SpotRow: {"wall_covered_pct": None},
    PanoramaView: {"live_candle": None, "hl_entry": None, "hl_entry_gap": None},
    TagGroup: dict.fromkeys(TAG_GROUP_KEYS),
    LiqCalibration: {"progress": None},
    SweptBand: {"end_ms": None, "px_lo": None, "px_hi": None},
    SqueezeCandidate: {"missing_factors": None},
    DualRow: {"price_diff_pct": None},
    DualRules: {"max_price_diff_pct": None},
    Outcome: {"btc_ret_pct": None, "peers_ret_pct": None},
    StagePerf: {"edges": ()},
    SqueezeBlock: {"unpaired": ()},
    FactorRow: {"evidence": None, "prior_sign": None},
    ScoreView: {"evidence": None, "factor_set_version": None},
    ScoreBlock: {"shadow_track": None, "replayed": ()},
    BaselineRow: {"source": "live"},
}
"""P6 新增的键与它们的默认值：默认值就是「旧快照不知道」（基准一栏旧版只有线上的）。"""

BLOCK_MODELS: dict[str, tuple[type[BaseModel], ...]] = {
    "range": (Breakout, RangeInfo),
    "pivots": (PivotPoint,),
    "derivatives": (SpotRow,),
    "panorama": (PanoramaView,),
    "hl_positions": (TagGroup,),
    "liq_est": (LiqCalibration, SweptBand),
    "squeeze": (
        SqueezeCandidate, DualRow, DualRules, Outcome, StagePerf, SqueezeBlock,
    ),
    "score": (FactorRow, ScoreView, ScoreBlock),
}  # fmt: skip


def _legacy(fixtures_dir: Path, block: str) -> dict[str, Any]:
    path = fixtures_dir / "legacy" / f"{block}-{UPGRADES[block][0]}.envelope.json"
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def _strip(value: Any, names: frozenset[str]) -> Any:
    """去掉 P6 新增的键（任意深度）。"""
    if isinstance(value, dict):
        return {k: _strip(v, names) for k, v in value.items() if k not in names}
    if isinstance(value, list):
        return [_strip(item, names) for item in value]
    return value


def _without_new_keys(block: str, payload: dict[str, Any]) -> Any:
    """一个块的 payload 去掉 P6 新键。

    有几个键同名不同处：统计块的 `source` 只有基准行里的是新键；评分块的 `factor_set_version`
    只有两版评分里的是新键，块级那个 1.0 就有；估算块的 `px_lo` / `px_hi` 只有已扫带里的是新键，
    估算带自己 1.0 就有。
    """
    if block.endswith("sentinel_stats"):
        rows = [{k: v for k, v in row.items() if k != "source"} for row in payload["baseline"]]
        return {**payload, "baseline": rows}
    if block == "liq_est":
        swept_names = frozenset(NEW_KEYS[SweptBand])
        rest = _strip(payload, frozenset(NEW_KEYS[LiqCalibration]))
        return {**rest, "swept": _strip(payload["swept"], swept_names)}
    names = frozenset(name for model in BLOCK_MODELS[block] for name in NEW_KEYS[model])
    if block != "score":
        return _strip(payload, names)
    stripped: dict[str, Any] = _strip(payload, names)
    return {**stripped, "factor_set_version": payload["factor_set_version"]}


@pytest.mark.parametrize("model", list(NEW_KEYS), ids=lambda m: m.__name__)
def test_new_keys_default_to_unknown(model: type[BaseModel]) -> None:
    for name, default in NEW_KEYS[model].items():
        field = model.model_fields[name]
        assert not field.is_required(), f"{name} 必须带默认值，旧快照才能读"
        assert field.default == default, name


@pytest.mark.parametrize("block", list(UPGRADES))
def test_registered_versions(block: str) -> None:
    assert BLOCK_SPECS[block].schema_version == f"{block}-{UPGRADES[block][1]}"


@pytest.mark.parametrize("block", list(UPGRADES))
def test_old_payload_still_validates(block: str, fixtures_dir: Path) -> None:
    """旧夹具原样通过现行模型；去掉新键后与旧 payload 逐字段相同、哈希也相同。"""
    raw = _legacy(fixtures_dir, block)
    assert raw["schema_version"] == f"{block}-{UPGRADES[block][0]}"
    assert _without_new_keys(block, raw["payload"]) == raw["payload"], "旧夹具里不该有新键"
    model = BLOCK_SPECS[block].payload_type.model_validate(raw["payload"])
    dumped = _without_new_keys(block, model.model_dump(mode="json", by_alias=True))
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
    """旧快照给「不知道」：不给 0，也不给「没有缺的因子」这类说法。"""
    squeeze = SqueezeBlock.model_validate(_legacy(fixtures_dir, "squeeze")["payload"])
    assert squeeze.candidates
    assert all(c.missing_factors is None for c in squeeze.candidates)
    assert squeeze.rules.dual.max_price_diff_pct is None
    hl = HlPositionsBlock.model_validate(_legacy(fixtures_dir, "hl_positions")["payload"])
    assert all(group.n > 0 and group.long_n is None for group in hl.tags)
    panorama = PanoramaBlock.model_validate(_legacy(fixtures_dir, "panorama")["payload"])
    assert {(view.hl_entry, view.hl_entry_gap) for view in panorama.views} == {(None, None)}
    score = ScoreBlock.model_validate(_legacy(fixtures_dir, "score")["payload"])
    assert score.factor_set_version
    assert score.live.factor_set_version is None, "块级那一套不等于评分绑定的那一套"
    assert {row.prior_sign for row in score.factors} == {None}
    stats = SentinelStatsBlock.model_validate(_legacy(fixtures_dir, "sentinel_stats")["payload"])
    assert {row.source for row in stats.rows} == {"live", "replay"}
    assert {row.source for row in stats.baseline} == {"live"}, "旧版的基准都是线上那段的"
