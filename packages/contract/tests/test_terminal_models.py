"""P1 六个块与 PriceTick 的模型：字段集合与规格一致、键必填、可空口径、内部约束。"""

from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from contract import (
    BLOCK_SPECS,
    BasisInfo,
    DerivativesBlock,
    ExpiryRow,
    FlowWindow,
    FundingRow,
    LadderBlock,
    LadderItem,
    MacroBlock,
    MacroItem,
    MarketBlock,
    MaxpainPull,
    NakedPoc,
    OiRow,
    OptionLevel,
    OptionsBlock,
    OptionsKpi,
    PriceTick,
    SpotRow,
    StructureBlock,
    VpLevels,
    Wall,
    Zone,
    build_envelope,
    parse_envelope,
)
from contract.samples import (
    build_derivatives_block,
    build_ladder_block,
    build_macro_block,
    build_market_block,
    build_options_block,
    build_structure_block,
)

SPEC_FIELDS: dict[type[BaseModel], list[str]] = {
    MarketBlock: [
        "symbol", "price", "change_24h_pct", "atr_1h", "atr_4h", "ma55_daily", "ma55_dist_pct",
        "ma55_bias", "cb_premium_usd", "cb_premium_pct", "options_kpi", "maxpain_pull",
        "data_health",
    ],
    OptionsKpi: ["dvol", "skew_25d_7d", "pc_ratio_oi", "gex_m", "gamma_flip"],
    MaxpainPull: ["pull", "mp_px", "rem_h", "expiry", "oi_share", "dist_atr", "decay_w"],
    DerivativesBlock: ["funding", "oi", "spot", "basis", "rule_version", "flow_windows"],
    FundingRow: [
        "venue", "rate_8h_pct", "interval_h", "d1", "d4", "d24", "oi_d4_pct", "px_d4_pct",
        "state_code", "state_label", "tone",
    ],
    OiRow: [
        "venue", "oi_btc", "oi_usd_m", "d4_btc", "d24_btc", "d24_pct", "flow_24h", "verdict",
        "missing_venues",
    ],
    FlowWindow: [
        "hours", "end_ms", "spot_net_btc", "spot_vol_btc", "perp_net_btc", "perp_vol_btc",
    ],
    SpotRow: [
        "venue", "net_24h_btc", "buy_24h_btc", "sell_24h_btc", "base_7d_btc", "base_30d_btc",
        "rate_1h", "rate_4h", "rate_24h", "zones_24h", "zones_72h", "walls",
        "wall_covered_pct",
    ],
    Zone: ["lo", "hi", "net_btc", "side"],
    Wall: ["side", "price", "btc", "usd_m", "persistence"],
    BasisInfo: [
        "val_pct", "z30", "mean30_pct", "std30_pct", "d1", "d4", "d24", "min24_pct",
        "max24_pct", "alert", "venues", "series_24h",
    ],
    StructureBlock: ["vp", "naked_pocs", "venues_used"],
    VpLevels: ["val", "poc", "vah", "bin_usd", "volume_btc", "va_rel"],
    NakedPoc: ["period", "period_start_ms", "price", "age_periods"],
    OptionsBlock: [
        "underlying", "dvol", "skew_25d_7d", "pc_ratio_oi", "gex_total_m", "gamma_flip",
        "dealer_assumption", "rule_version", "expiries", "gex_profile", "levels",
    ],
    ExpiryRow: [
        "expiry", "rem_h", "oi_btc", "oi_share", "max_pain", "call_wall", "put_wall",
        "expected_move_up", "expected_move_dn", "atm_iv",
    ],
    OptionLevel: ["kind", "price", "label", "expiry"],
    LadderBlock: [
        "price", "bucket_usd", "categories", "upcoming", "past", "view_pct", "rule_version",
    ],
    LadderItem: [
        "price", "cat", "label", "detail", "strength", "priority", "side", "amount_m", "kv",
        "time_ms", "dir",
    ],
    MacroBlock: ["items", "events"],
    MacroItem: [
        "id", "title", "available", "reason", "value", "unit", "change_7d_pct", "as_of_ms",
        "source", "kv", "note", "attribution", "stale",
    ],
    PriceTick: ["symbol", "price", "ts_ms"],
}  # fmt: skip

MINOR_UPGRADE_DEFAULTED: dict[type[BaseModel], set[str]] = {
    DerivativesBlock: {"flow_windows"},
    OiRow: {"missing_venues"},
    SpotRow: {"wall_covered_pct"},
    LadderBlock: {"view_pct", "rule_version"},
    LadderItem: {"time_ms", "dir"},
    MacroBlock: {"events"},
    MacroItem: {"kv", "note", "attribution", "stale"},
}
"""小版本升级为兼容旧 payload 而带默认值的键（仅此几个；序列化时恒输出）。"""

BUILDERS = {
    "market": build_market_block,
    "derivatives": build_derivatives_block,
    "structure": build_structure_block,
    "options": build_options_block,
    "ladder": build_ladder_block,
    "macro": build_macro_block,
}

EXPECTED_SPECS = {
    "market": ("market-1.0", 60),
    "derivatives": ("derivatives-1.2", 60),
    "structure": ("structure-1.0", 60),
    "options": ("options-1.0", 300),
    "ladder": ("ladder-1.2", 60),
    "macro": ("macro-1.1", 3600),
}


@pytest.mark.parametrize("model", list(SPEC_FIELDS), ids=lambda m: m.__name__)
def test_field_sets_match_spec_and_every_key_is_required(model: type[BaseModel]) -> None:
    assert list(model.model_fields) == SPEC_FIELDS[model]
    optional = {name for name, f in model.model_fields.items() if not f.is_required()}
    assert optional == MINOR_UPGRADE_DEFAULTED.get(model, set()), "键必填（可空也要显式给 null）"


@pytest.mark.parametrize("block", list(EXPECTED_SPECS))
def test_blocks_are_registered_with_version_and_cadence(block: str) -> None:
    spec = BLOCK_SPECS[block]
    assert (spec.schema_version, spec.default_cadence_s) == EXPECTED_SPECS[block]
    assert isinstance(BUILDERS[block](), spec.payload_type)


def test_p0_blocks_keep_their_registration() -> None:
    assert BLOCK_SPECS["squeeze"].schema_version == "squeeze-1.2"
    assert BLOCK_SPECS["core"].schema_version == "core-1.0"
    p2 = {"range", "pivots", "sentinels"}
    p3 = {
        "hl_positions", "cex_positions", "liq_est", "panorama", "chain_ladder", "chain_sentinels",
    }  # fmt: skip
    p4 = {"score", "sentinel_stats"}
    p5 = {"chain_sentinel_stats"}
    assert set(BLOCK_SPECS) == {"squeeze", "core", *EXPECTED_SPECS} | p2 | p3 | p4 | p5


@pytest.mark.parametrize("block", list(EXPECTED_SPECS))
def test_envelope_round_trip(block: str) -> None:
    payload = BUILDERS[block]()
    envelope = build_envelope(
        block, payload, generated_ms=1_797_674_400_000, cadence_s=EXPECTED_SPECS[block][1]
    )
    raw = envelope.model_dump(mode="json", by_alias=True)
    assert parse_envelope(block, raw) == envelope


def _dump(model: BaseModel) -> dict[str, Any]:
    return model.model_dump(mode="json")


def test_numeric_fields_accept_null_but_not_missing() -> None:
    market = _dump(build_market_block())
    nulled = {**market, "price": None, "atr_4h": None, "ma55_bias": None, "maxpain_pull": None}
    assert MarketBlock.model_validate(nulled).price is None
    missing = {k: v for k, v in market.items() if k != "atr_1h"}
    with pytest.raises(ValidationError):
        MarketBlock.model_validate(missing)
    with pytest.raises(ValidationError):
        MarketBlock.model_validate({**market, "price": float("nan")})


def test_funding_rows_must_follow_fixed_venue_order() -> None:
    block = _dump(build_derivatives_block())
    assert [r["venue"] for r in block["funding"]] == ["binance", "bybit", "okx", "hyperliquid"]
    assert [r["venue"] for r in block["oi"]] == [
        "total", "binance_usdm", "bybit", "okx", "binance_coinm", "hyperliquid",
    ]  # fmt: skip
    assert [r["venue"] for r in block["spot"]] == ["binance", "coinbase"]
    for key in ("funding", "oi", "spot"):
        with pytest.raises(ValidationError, match="固定顺序"):
            DerivativesBlock.model_validate({**block, key: list(reversed(block[key]))})


def test_funding_state_fields_are_all_or_nothing() -> None:
    row = _dump(build_derivatives_block().funding[0])
    assert FundingRow.model_validate({**row, "state_code": None, "state_label": None, "tone": None})
    with pytest.raises(ValidationError, match="state_code"):
        FundingRow.model_validate({**row, "state_label": None})


def test_zone_and_wall_constraints() -> None:
    with pytest.raises(ValidationError, match="hi"):
        Zone(lo=97_500.0, hi=97_000.0, net_btc=12.0, side="buy")
    with pytest.raises(ValidationError, match="net_btc"):
        Zone(lo=97_000.0, hi=97_500.0, net_btc=12.0, side="sell")
    assert Zone(lo=97_000.0, hi=97_500.0, net_btc=-12.0, side="sell").side == "sell"
    with pytest.raises(ValidationError):
        Wall(side="bid", price=97_000.0, btc=-1.0, usd_m=1.0, persistence="new")


def test_series_must_be_ascending() -> None:
    basis = _dump(build_derivatives_block().basis)
    assert len(basis["series_24h"]) >= 24
    with pytest.raises(ValidationError, match="升序"):
        BasisInfo.model_validate({**basis, "series_24h": list(reversed(basis["series_24h"]))})


def test_vp_levels_ordering() -> None:
    with pytest.raises(ValidationError, match="val ≤ poc ≤ vah"):
        VpLevels(val=97_000.0, poc=96_000.0, vah=98_000.0, bin_usd=10.0, volume_btc=1.0,
                 va_rel="inside")  # fmt: skip


def test_options_ordering_constraints() -> None:
    block = _dump(build_options_block())
    with pytest.raises(ValidationError, match="expiries"):
        OptionsBlock.model_validate({**block, "expiries": list(reversed(block["expiries"]))})
    with pytest.raises(ValidationError, match="gex_profile"):
        OptionsBlock.model_validate({**block, "gex_profile": list(reversed(block["gex_profile"]))})
    with pytest.raises(ValidationError):
        ExpiryRow.model_validate({**block["expiries"][0], "expiry": "25DEC26"})


def test_ladder_items_must_reference_declared_categories() -> None:
    block = _dump(build_ladder_block())
    bad_item = {**block["upcoming"][0], "cat": "whale"}
    with pytest.raises(ValidationError, match="whale"):
        LadderBlock.model_validate({**block, "upcoming": [bad_item]})
    with pytest.raises(ValidationError):
        LadderItem.model_validate({**block["upcoming"][0], "priority": 101})
    with pytest.raises(ValidationError):
        LadderItem.model_validate({**block["upcoming"][0], "kv": [["只有键"]]})


def test_macro_unavailable_item_needs_reason_and_no_value() -> None:
    base = {
        "id": "etf_flow", "title": "美股现货 ETF 净流", "available": False, "reason": "未接入",
        "value": None, "unit": None, "change_7d_pct": None, "as_of_ms": None, "source": None,
    }  # fmt: skip
    assert MacroItem.model_validate(base).available is False
    with pytest.raises(ValidationError, match="reason"):
        MacroItem.model_validate({**base, "reason": None})
    with pytest.raises(ValidationError, match="value"):
        MacroItem.model_validate({**base, "value": 1.0})
    with pytest.raises(ValidationError, match="id"):
        MacroBlock.model_validate({"items": [base, base]})


def test_price_tick() -> None:
    tick = PriceTick(symbol="BTC", price=97_412.5, ts_ms=1_797_674_400_000)
    assert _dump(tick) == {"symbol": "BTC", "price": 97_412.5, "ts_ms": 1_797_674_400_000}
    for bad in ({"price": 0}, {"price": -1.0}, {"symbol": "btc"}, {"symbol": ""}, {"ts_ms": -1}):
        with pytest.raises(ValidationError):
            PriceTick.model_validate({**_dump(tick), **bad})
    with pytest.raises(ValidationError):
        PriceTick.model_validate({**_dump(tick), "venue": "binance"})


def test_oi_and_naked_poc_basics() -> None:
    oi = _dump(build_derivatives_block().oi[1])
    assert OiRow.model_validate({**oi, "flow_24h": None}).flow_24h is None
    with pytest.raises(ValidationError):
        OiRow.model_validate({**oi, "flow_24h": {**oi["flow_24h"], "open_long": -1.0}})
    with pytest.raises(ValidationError):
        NakedPoc(period="day", period_start_ms=1, price=97_000.0, age_periods=0)
    spot = _dump(build_derivatives_block().spot[0])
    with pytest.raises(ValidationError):
        SpotRow.model_validate({**spot, "zones_24h": spot["zones_24h"] * 2})
    assert StructureBlock.model_validate(_dump(build_structure_block())).venues_used
