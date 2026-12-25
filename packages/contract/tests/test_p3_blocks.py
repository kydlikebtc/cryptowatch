"""P3 六个新块：字段集合、注册、地址脱敏、模型约束。"""

import hashlib
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from contract import (
    BLOCK_SPECS,
    FULL_ADDRESS_PATTERN,
    BatchItem,
    BigLayer,
    CexPositionsBlock,
    CexTilt,
    CostBand,
    HlCoverage,
    HlLayer,
    HlLiqEvent,
    HlPositionsBlock,
    LadderBlock,
    LeverageWeight,
    LiqBand,
    LiqCalibration,
    LiqEstBin,
    LiqEstBlock,
    LiqMagnet,
    LiqMap,
    LiqMapBin,
    LiqProfile,
    NetLayer,
    PanoramaBlock,
    PanoramaLanes,
    PanoramaView,
    PnlQuadrant,
    QuadLayer,
    RecentMove,
    RecentPnl,
    SentinelsBlock,
    SmartEvent,
    SweptBand,
    TagGroup,
    TiltConsensus,
    TiltDerived,
    TiltRow,
    UnavailableItem,
    VenueBatches,
    VenueLots,
    VenueMmr,
    addr_id,
    addr_short,
    hl_event_id,
)
from contract.samples import (
    P3_BLOCKS,
    build_cex_positions_block,
    build_hl_positions_block,
    build_liq_est_block,
    build_panorama_block,
    sample_address,
)

Payload = dict[str, Any]

SPEC_FIELDS: dict[type[BaseModel], list[str]] = {
    HlPositionsBlock: [
        "symbol", "price", "as_of_ms", "rule_version", "profile_rule_version", "coverage",
        "liq_map", "quadrants", "net_upnl_pct", "cost_bands", "tags", "smart_events",
        "liq_events", "attributions", "data_health",
    ],
    HlCoverage: [
        "pct", "tracked_usd_m", "oi_usd_m", "oi_basis", "tracked_n", "hot_n", "stale_n",
        "universe_n", "liq_px_missing_pct", "state",
    ],
    LiqMap: ["bin_usd", "min_pos_usd", "range_pct", "bins", "magnet"],
    LiqMapBin: ["px", "long_usd_m", "short_usd_m", "n"],
    LiqMagnet: ["bias", "up_w_m", "dn_w_m", "up_px", "dn_px", "label", "range_pct"],
    PnlQuadrant: ["id", "n", "ntl_usd_m", "upnl_usd_m", "share_pct", "top_band_lo"],
    CostBand: [
        "lo", "hi", "long_usd_m", "short_usd_m", "n", "state_code", "state_label",
        "cohort_remain_pct", "add_1h_usd_m", "sub_1h_usd_m",
    ],
    TagGroup: [
        "tag", "n", "long_usd_m", "short_usd_m", "long_n", "short_n", "long_avg_px",
        "short_avg_px", "long_upnl_usd_m", "short_upnl_usd_m", "long_win_pct", "short_win_pct",
        "flow_1h", "flow_24h",
    ],
    SmartEvent: [
        "id", "ts_ms", "addr_id", "addr_short", "tag", "is_whale", "action", "side", "delta_btc",
        "delta_usd_m", "pos_btc", "pos_usd_m", "price", "leverage", "entry_px", "liq_px",
        "confirmed", "recent", "d7",
    ],
    RecentMove: ["ts_ms", "action", "side", "delta_btc"],
    RecentPnl: ["pnl_usd", "rounds_n", "win_rate_pct"],
    HlLiqEvent: [
        "id", "ts_ms", "addr_id", "addr_short", "side", "size_btc", "price", "ntl_usd_m",
        "method", "closed_pnl_usd", "prev_account_value_usd", "damage_pct",
    ],
    CexPositionsBlock: [
        "symbol", "price", "as_of_ms", "rule_version", "tilt", "batches", "unavailable",
    ],
    CexTilt: ["rows", "derived", "consensus", "notes"],
    TiltRow: ["venue", "kind", "long_share_pct", "d1h", "d24h", "pctl", "z", "as_of_ms"],
    TiltDerived: ["venue", "size_ratio", "divergence_pp", "net_long_index"],
    TiltConsensus: ["label", "z_binance", "z_okx", "z_min"],
    VenueBatches: ["venue", "state", "baseline_btc", "valid_hours", "items", "lots"],
    BatchItem: [
        "id", "side", "first_ms", "hours", "size_btc", "size_usd_m", "cost_lo", "cost_mid",
        "cost_hi", "range_lo", "range_hi", "confidence", "retained_pct", "retained_method",
        "pnl_pct", "status", "status_label", "status_since_ms", "cleared_reason", "cross_venue",
        "hl_resonance",
    ],
    VenueLots: ["long_btc", "short_btc", "long_in_profit_pct", "short_in_profit_pct", "window_h"],
    LiqEstBlock: [
        "symbol", "price", "as_of_ms", "rule_version", "venues_used", "model_share_pct",
        "calibration", "profiles", "swept", "unavailable", "disclaimer",
    ],
    LiqCalibration: ["status", "as_of_ms", "lift", "spearman", "days", "progress"],
    LiqProfile: ["id", "window_h", "half_life_h", "leverage", "mmr", "bands", "bins"],
    LeverageWeight: ["lev", "w"],
    VenueMmr: ["venue", "mmr"],
    LiqBand: ["px_lo", "px_hi", "side", "rel", "strength", "amount_m", "resonance"],
    LiqEstBin: ["px", "long_rel", "short_rel"],
    SweptBand: [
        "ts_ms", "px", "side", "profile", "rel", "model_usd_m", "actual_usd_m",
        "actual_lower_bound", "end_ms", "px_lo", "px_hi",
    ],
    PanoramaBlock: ["symbol", "as_of_ms", "rule_version", "primary_venue", "views"],
    PanoramaView: [
        "id", "col_ms", "cols", "start_ms", "bin_usd", "candles", "net", "quad", "hl", "big",
        "lanes", "live_candle", "hl_entry", "hl_entry_gap",
    ],
    NetLayer: ["venues_used", "cells"],
    QuadLayer: ["unknown_pct", "cells"],
    HlLayer: ["min_pos_usd", "cells"],
    BigLayer: ["tiers_usd", "since_ms", "cells"],
    PanoramaLanes: [
        "cvd_btc", "oi_btc", "liq_long_usd_m", "liq_short_usd_m", "liq_lower_bound",
    ],
    UnavailableItem: ["id", "title", "reason"],
}  # fmt: skip
MINOR_UPGRADE_DEFAULTED: dict[type[BaseModel], set[str]] = {
    TagGroup: set(SPEC_FIELDS[TagGroup][4:]),
    LiqCalibration: {"progress"},
    SweptBand: {"end_ms", "px_lo", "px_hi"},
    PanoramaView: {"live_candle", "hl_entry", "hl_entry_gap"},
}
"""1.1 为兼容 1.0 payload 而带默认值的键（仅此几个；序列化时恒输出）。"""


@pytest.fixture
def hl() -> Payload:
    return build_hl_positions_block().model_dump(mode="json")


@pytest.fixture
def cex() -> Payload:
    return build_cex_positions_block().model_dump(mode="json")


@pytest.fixture
def liq() -> Payload:
    return build_liq_est_block().model_dump(mode="json")


@pytest.fixture(scope="module")
def pano_source() -> Payload:
    return build_panorama_block().model_dump(mode="json")


@pytest.fixture
def view(pano_source: Payload) -> Payload:
    """4h 视图的一份副本（顶层浅拷贝，测试只替换整个键）。"""
    return dict(pano_source["views"][1])


@pytest.mark.parametrize(("model", "fields"), SPEC_FIELDS.items(), ids=lambda v: str(v)[:60])
def test_model_fields_match_spec(model: type[BaseModel], fields: list[str]) -> None:
    assert list(model.model_fields) == fields
    optional = {name for name, info in model.model_fields.items() if not info.is_required()}
    assert optional == MINOR_UPGRADE_DEFAULTED.get(model, set()), "键必填，缺数据为 null"


def test_blocks_are_registered() -> None:
    expected = {
        "hl_positions": ("hl_positions-1.1", 60, HlPositionsBlock),
        "cex_positions": ("cex_positions-1.0", 300, CexPositionsBlock),
        "liq_est": ("liq_est-1.1", 300, LiqEstBlock),
        "panorama": ("panorama-1.1", 60, PanoramaBlock),
        "chain_ladder": ("chain_ladder-1.1", 60, LadderBlock),
        "chain_sentinels": ("chain_sentinels-1.1", 60, SentinelsBlock),
    }
    assert set(P3_BLOCKS) == set(expected)
    for name, (version, cadence_s, model) in expected.items():
        spec = BLOCK_SPECS[name]
        assert (spec.schema_version, spec.default_cadence_s) == (version, cadence_s)
        assert spec.payload_type is model


# ---------- 地址脱敏 ----------


def test_address_helpers() -> None:
    address = sample_address(1)
    assert FULL_ADDRESS_PATTERN.fullmatch(address)
    assert addr_id(address) == hashlib.sha256(address.encode()).hexdigest()[:12]
    assert addr_short(address) == f"{address[:6]}…{address[-4:]}"
    assert hl_event_id(address, 7) == f"{addr_id(address)}:7"


@pytest.mark.parametrize("bad", ["", "0x12", sample_address(1).upper(), sample_address(1)[2:]])
def test_address_helpers_reject_malformed_without_leaking(bad: str) -> None:
    for func in (addr_id, addr_short):
        with pytest.raises(ValueError, match="地址必须是小写") as excinfo:
            func(bad)
        assert not bad or bad not in str(excinfo.value)


def test_event_id_rejects_negative_key() -> None:
    with pytest.raises(ValueError, match="不能为负数"):
        hl_event_id(sample_address(1), -1)


def test_full_address_cannot_enter_the_block(hl: Payload) -> None:
    event = {**hl["smart_events"][0], "addr_short": sample_address(1)}
    with pytest.raises(ValidationError, match="addr_short"):
        HlPositionsBlock.model_validate({**hl, "smart_events": [event]})


# ---------- hl_positions ----------


def test_census_requires_null_maps(hl: Payload) -> None:
    census = {**hl["coverage"], "pct": 12.0, "state": "census"}
    empty: Payload = {"liq_map": None, "quadrants": None, "net_upnl_pct": None, "cost_bands": None}
    block = HlPositionsBlock.model_validate({**hl, "coverage": census, **empty})
    assert block.smart_events, "普查阶段事件照常给"
    for key in empty:
        with pytest.raises(ValidationError, match="census"):
            HlPositionsBlock.model_validate({**hl, "coverage": census, **empty, key: hl[key]})


def test_warming_only_blocks_magnet(hl: Payload) -> None:
    warming = {**hl["coverage"], "pct": 55.0, "state": "warming"}
    with pytest.raises(ValidationError, match="warming"):
        HlPositionsBlock.model_validate({**hl, "coverage": warming})
    liq_map = {**hl["liq_map"], "magnet": None}
    HlPositionsBlock.model_validate({**hl, "coverage": warming, "liq_map": liq_map})


def test_unknown_coverage_is_census(hl: Payload) -> None:
    with pytest.raises(ValidationError, match="census"):
        HlCoverage.model_validate({**hl["coverage"], "pct": None})


def test_hl_orderings_are_enforced(hl: Payload) -> None:
    for key in ("quadrants", "tags", "cost_bands", "smart_events", "liq_events"):
        with pytest.raises(ValidationError, match=key):
            HlPositionsBlock.model_validate({**hl, key: hl[key][::-1]})
    with pytest.raises(ValidationError, match="升序"):
        LiqMap.model_validate({**hl["liq_map"], "bins": hl["liq_map"]["bins"][::-1]})


def test_cost_band_flow_only_at_price(hl: Payload) -> None:
    band = next(b for b in hl["cost_bands"] if b["state_code"] != "at_price")
    with pytest.raises(ValidationError, match="现价所在带"):
        CostBand.model_validate({**band, "add_1h_usd_m": 1.0})
    with pytest.raises(ValidationError, match="lo < hi"):
        CostBand.model_validate({**band, "hi": band["lo"]})


# ---------- cex_positions ----------


def test_tilt_rows_are_fixed(cex: Payload) -> None:
    tilt = cex["tilt"]
    for key in ("rows", "derived"):
        with pytest.raises(ValidationError, match=key):
            CexTilt.model_validate({**tilt, key: tilt[key][::-1]})
    with pytest.raises(ValidationError, match="必须为 null"):
        TiltConsensus.model_validate({**tilt["consensus"], "z_okx": None})
    TiltConsensus.model_validate({**tilt["consensus"], "z_okx": None, "label": None})


def test_batch_item_constraints(cex: Payload) -> None:
    item = cex["batches"][0]["items"][0]
    bad: list[tuple[Payload, str]] = [
        ({"cost_lo": item["cost_hi"] + 1}, "cost_lo"),
        ({"range_lo": item["range_hi"] + 1}, "range_lo"),
        ({"cleared_reason": "stop"}, "cleared_reason"),
        ({"status": "cleared"}, "cleared_reason"),
        ({"first_ms": item["first_ms"] + 1}, "id 须等于"),
    ]
    for patch, message in bad:
        with pytest.raises(ValidationError, match=message):
            BatchItem.model_validate({**item, **patch})


def test_unknown_side_batch(cex: Payload) -> None:
    item = next(i for i in cex["batches"][0]["items"] if i["side"] == "unknown")
    with pytest.raises(ValidationError, match="方向不明"):
        BatchItem.model_validate({**item, "pnl_pct": 1.0})
    cleared = {**item, "status": "cleared", "cleared_reason": "flat"}
    BatchItem.model_validate(cleared)
    with pytest.raises(ValidationError, match="方向不明"):
        BatchItem.model_validate({**cleared, "cleared_reason": "stop"})


def test_venue_batches_constraints(cex: Payload) -> None:
    venue = cex["batches"][0]
    with pytest.raises(ValidationError, match="items 必须为空"):
        VenueBatches.model_validate({**venue, "state": "warming"})
    with pytest.raises(ValidationError, match="降序"):
        VenueBatches.model_validate({**venue, "items": venue["items"][::-1]})
    with pytest.raises(ValidationError, match="本所名"):
        VenueBatches.model_validate({**venue, "venue": "bybit"})
    with pytest.raises(ValidationError, match="batches 必须依次"):
        CexPositionsBlock.model_validate({**cex, "batches": cex["batches"][::-1]})


# ---------- liq_est ----------


def _with_amount(liq: Payload) -> Payload:
    first, *rest = liq["profiles"]
    band = {**first["bands"][0], "amount_m": 12.0}
    return {**liq, "profiles": [{**first, "bands": [band, *first["bands"][1:]]}, *rest]}


def test_amounts_need_calibration(liq: Payload) -> None:
    calibrated = {
        "status": "calibrated", "as_of_ms": 1_797_674_400_000, "lift": 1.8, "spearman": 0.4,
        "days": 41,
    }  # fmt: skip
    for status in ("uncalibrated", "stale"):
        current = {**_with_amount(liq), "calibration": {**calibrated, "status": status}}
        with pytest.raises(ValidationError, match="未校准"):
            LiqEstBlock.model_validate(current)
    LiqEstBlock.model_validate({**_with_amount(liq), "calibration": calibrated})
    swept = [{**liq["swept"][0], "model_usd_m": 3.0}]
    with pytest.raises(ValidationError, match="未校准"):
        LiqEstBlock.model_validate({**liq, "swept": swept})


def test_liq_est_insufficient_data_shape(liq: Payload) -> None:
    profiles = [{**p, "bands": [], "bins": [], "mmr": []} for p in liq["profiles"]]
    block = LiqEstBlock.model_validate(
        {**liq, "venues_used": [], "model_share_pct": None, "profiles": profiles, "swept": []}
    )
    assert block.profiles[0].bands == ()


def test_liq_est_orderings(liq: Payload) -> None:
    for key, message in (("profiles", "profiles"), ("venues_used", "顺序"), ("swept", "降序")):
        with pytest.raises(ValidationError, match=message):
            LiqEstBlock.model_validate({**liq, key: liq[key][::-1]})
    profile = liq["profiles"][0]
    for key in ("bands", "bins"):
        with pytest.raises(ValidationError, match=key):
            LiqProfile.model_validate({**profile, key: profile[key][::-1]})
    many = [{**profile["bands"][0], "px_lo": 90_000.0 - i} for i in range(6)]
    with pytest.raises(ValidationError, match="每侧至多"):
        LiqProfile.model_validate({**profile, "bands": many})
    with pytest.raises(ValidationError, match="px_lo < px_hi"):
        LiqBand.model_validate({**profile["bands"][0], "px_hi": 1.0})


# ---------- panorama ----------


def test_panorama_view_grid(view: Payload) -> None:
    candles, lanes = view["candles"], view["lanes"]
    bad: list[tuple[Payload, str]] = [
        ({"start_ms": view["start_ms"] + 1}, "对齐"),
        ({"candles": candles[::-1]}, "candles"),
        ({"candles": [[candles[0][0] - view["col_ms"], *candles[0][1:]]]}, "candles"),
        ({"candles": [[candles[0][0] + 1, *candles[0][1:]]]}, "candles"),
        ({"lanes": {**lanes, "cvd_btc": lanes["cvd_btc"][1:]}}, "泳道"),
    ]
    for patch, message in bad:
        with pytest.raises(ValidationError, match=message):
            PanoramaView.model_validate({**view, **patch})
    PanoramaView.model_validate({**view, "candles": candles[2:]})


def test_panorama_layers_are_ordered_and_bounded(view: Payload) -> None:
    for key in ("net", "quad", "hl", "big"):
        layer = view[key]
        with pytest.raises(ValidationError, match=f"{key}.cells"):
            PanoramaView.model_validate({**view, key: {**layer, "cells": layer["cells"][::-1]}})
        outside = [[view["cols"], *layer["cells"][0][1:]]]
        with pytest.raises(ValidationError, match="列下标"):
            PanoramaView.model_validate({**view, key: {**layer, "cells": outside}})
        PanoramaView.model_validate({**view, key: None})
    many = [[0, float(i), 1.0] for i in range(1_201)]
    with pytest.raises(ValidationError, match="1200"):
        PanoramaView.model_validate({**view, "net": {**view["net"], "cells": many}})


def test_panorama_needs_six_views(pano_source: Payload) -> None:
    with pytest.raises(ValidationError, match="views"):
        PanoramaBlock.model_validate({**pano_source, "views": pano_source["views"][:5]})
