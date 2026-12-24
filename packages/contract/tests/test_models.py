"""contract 模型：不可变、禁止多余字段、可空字段必须显式给出。"""

import json
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

import contract
from contract import (
    Outcome,
    SignalOutcomes,
    SignalRow,
    SqueezeBlock,
    SqueezeCandidate,
    StageStat,
)
from contract.samples import build_squeeze_envelope


def _block() -> SqueezeBlock:
    return build_squeeze_envelope().payload


def _candidate_dict() -> dict[str, Any]:
    return _block().candidates[0].model_dump(mode="json")


def _all_models() -> list[type[BaseModel]]:
    return [
        obj
        for name in contract.__all__
        if isinstance(obj := getattr(contract, name), type) and issubclass(obj, BaseModel)
    ]


def test_every_exported_model_is_frozen_and_forbids_extra() -> None:
    models = _all_models()
    assert len(models) >= 25
    for model in models:
        assert model.model_config.get("frozen") is True, model.__name__
        assert model.model_config.get("extra") == "forbid", model.__name__


def test_candidate_cannot_be_mutated() -> None:
    candidate = _block().candidates[0]
    with pytest.raises(ValidationError):
        candidate.price = 1.0  # type: ignore[misc]


def test_candidate_field_set_matches_spec() -> None:
    assert list(SqueezeCandidate.model_fields) == [
        "exchange", "sym", "inst_id", "price", "chg_4h_pct", "chg_24h_pct", "vol_24h_m",
        "oi_m", "oi_vol_ratio", "doi_24h_pct", "doi_48h_pct", "has_spot", "fr_int_h",
        "funding_pct", "basis_pct", "top_ls", "glb_ls", "ls_div", "taker_bs", "dd_7d_pct",
        "max_3d_30d_pct", "squeeze_score", "factor_scores", "stage_code", "stage_label",
        "triggers", "action_hint", "rule_version", "updated_ms", "is_dual", "cross_tag",
        "cross_prio", "peer_score", "peer_stage", "trade_url", "trigger_hits", "stage_entered_ms",
        "missing_factors",
    ]  # fmt: skip


def test_every_candidate_field_is_required_even_when_nullable() -> None:
    optional = {name for name, f in SqueezeCandidate.model_fields.items() if not f.is_required()}
    assert optional == {"trigger_hits", "stage_entered_ms", "missing_factors"}, (
        "只有 1.1、1.2 新增的键带默认值"
    )
    data = _candidate_dict()
    del data["oi_m"]
    with pytest.raises(ValidationError, match="oi_m"):
        SqueezeCandidate.model_validate(data)
    data = {**_candidate_dict(), "oi_m": None}
    assert SqueezeCandidate.model_validate(data).oi_m is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("exchange", "bybit"),
        ("stage_code", "MOON"),
        ("squeeze_score", 101),
        ("squeeze_score", -1),
        ("squeeze_score", 55.5),
        ("price", 0),
        ("price", "NaN"),
        ("vol_24h_m", -1),
        ("cross_prio", 5),
        ("unknown_field", 1),
    ],
)
def test_candidate_rejects_invalid_values(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        SqueezeCandidate.model_validate({**_candidate_dict(), field: value})


def test_factor_scores_must_be_non_negative_ints() -> None:
    data = _candidate_dict()
    data["factor_scores"] = {**data["factor_scores"], "f3": -1}
    with pytest.raises(ValidationError):
        SqueezeCandidate.model_validate(data)


def test_signal_outcomes_use_window_keys_on_the_wire() -> None:
    outcome = Outcome(ret_pct=3.2, mfe_pct=7.9, mae_pct=-1.4, filled_ms=1_000)
    outcomes = SignalOutcomes(h4=outcome, h24=None, h48=None, h72=None)
    dumped = outcomes.model_dump(mode="json")
    assert list(dumped) == ["4h", "24h", "48h", "72h"]
    assert dumped["24h"] is None
    assert SignalOutcomes.model_validate(dumped) == outcomes
    assert json.loads(outcomes.model_dump_json())["4h"]["ret_pct"] == 3.2


def test_signal_outcomes_require_all_four_windows() -> None:
    with pytest.raises(ValidationError):
        SignalOutcomes.model_validate({"4h": None, "24h": None, "48h": None})


def test_signal_row_and_stage_stat_reject_bad_values() -> None:
    signal = _block().signals[0].model_dump(mode="json")
    with pytest.raises(ValidationError):
        SignalRow.model_validate({**signal, "score": 120})
    stat = _block().stage_stats[0].model_dump(mode="json")
    with pytest.raises(ValidationError):
        StageStat.model_validate({**stat, "count": -1})
    with pytest.raises(ValidationError):
        StageStat.model_validate({**stat, "win_rate_24h_pct": 101})


def test_sequences_are_tuples() -> None:
    block = _block()
    for value in (block.candidates, block.dual, block.signals, block.stage_stats):
        assert isinstance(value, tuple)
    assert isinstance(block.candidates[0].triggers, tuple)
    assert isinstance(block.run.errors, tuple)


def test_rules_tiers_must_not_be_empty() -> None:
    rules = _block().rules.model_dump(mode="json")
    rules["factors"]["f3"]["doi_gte"] = []
    with pytest.raises(ValidationError):
        type(_block().rules).model_validate(rules)
