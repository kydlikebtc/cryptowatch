"""因子规格：规则文件逐条核对规格 3.3 的表，外加类型不变量与参数视图。"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from quant.factors.metrics import BREAKOUT_STATES, METRICS, WAVE_PHASES, metric_spec
from quant.factors.params import Params
from quant.factors.spec import (
    FACTOR_FAMILIES,
    FactorSet,
    FactorValue,
    NormSpec,
    RawResult,
    is_registered,
    load_factor_set,
    parse_factor_set,
)
from quant.rules import RulesError, read_rules

# (id, 标准化, 窗口天数, 级别, 先验)；顺序即规格表的顺序。类别因子的「映射」记 1。
SPEC_TABLE: tuple[tuple[str, str, int | None, str, int], ...] = (
    ("F_zperp_24h", "z_given", None, "A", 1),
    ("F_zperp_7d", "z_given", None, "A", 1),
    ("F_zspot_24h", "z_given", None, "A", 1),
    ("F_zspot_4h", "robust_z", 30, "A", 1),
    ("F_spot_perp24", "z_given", None, "A", 1),
    ("F_taker_ratio_4h", "pctile", 90, "A", 1),
    ("F_cb_premium", "robust_z", 30, "A", 1),
    ("F_cvd_px_gap", "linear_clip", None, "A", 0),
    ("F_spot_share_24h", "pctile", 30, "A", 0),
    ("P_basis_z30", "z_given", None, "A", -1),
    ("P_basis_chg_4h", "linear_clip", None, "A", 0),
    ("P_funding_8h", "pctile", 365, "A", -1),
    ("P_funding_chg_24h", "pctile", 365, "A", 0),
    ("P_funding_disp", "pctile", 90, "B", 0),
    ("P_oi_chg_4h", "robust_z", 30, "B", 0),
    ("P_oi_chg_24h", "robust_z", 30, "B", 0),
    ("P_oi_px_quadrant", "category", None, "B", 1),
    ("P_oi_to_vol", "pctile", 90, "B", 0),
    ("P_ls_top_pos", "pctile", 90, "B", 0),
    ("P_ls_global", "pctile", 90, "B", 0),
    ("P_ls_div", "pctile", 90, "B", 0),
    ("P_liq_imb_1h", "linear_clip", None, "C", 0),
    ("P_trap_net", "linear_clip", None, "B", 1),
    ("O_dvol_pct", "pct_given", None, "A", 0),
    ("O_dvol_chg_24h", "robust_z", 90, "A", 0),
    ("O_rv_iv", "pctile", 365, "A", 0),
    ("O_maxpain_pull", "linear_clip", None, "C", 1),
    ("O_flip_dist_atr", "linear_clip", None, "C", 1),
    ("O_gex_norm", "linear_clip", None, "C", 0),
    ("O_skew_25d_7d", "pctile", 90, "C", 0),
    ("O_pc_ratio_oi", "pctile", 90, "C", 0),
    ("V_mkt24h", "log_ratio", None, "A", 0),
    ("V_atr_pct_4h", "pctile", 90, "A", 0),
    ("V_rv_ratio", "log_ratio", None, "A", 0),
    ("V_vol_rel_4h", "log_ratio", None, "A", 0),
    ("V_range_compress", "pctile", 90, "A", 0),
    ("V_liq_burst", "log_ratio", None, "C", 0),
    ("S_ma55_dist", "linear_clip", None, "A", 1),
    ("S_mom_24h", "linear_clip", None, "A", 1),
    ("S_mom_7d", "linear_clip", None, "A", 1),
    ("S_va_pos", "category", None, "B", 1),
    ("S_naked_poc_pull", "linear_clip", None, "B", 1),
    ("S_range_pos_4h", "pct_given", None, "B", 0),
    ("S_box_age_rel", "log_ratio", None, "B", 0),
    ("S_pivot_leg", "linear_clip", None, "B", 0),
    ("S_div_active", "linear_clip", None, "B", 0),
    ("S_breakout_state", "category", None, "B", 1),
    ("S_wave_phase", "category", None, "B", 1),
    ("E_stable_chg_7d", "robust_z", 365, "A", 1),
    ("E_btc_qqq", "robust_z", 90, "B", 1),
    ("E_onchain_nrpl", "linear_clip", None, "A", 0),
    ("E_onchain_cdd", "pctile", 90, "A", 0),
    ("E_event_window", "category", None, "C", 0),
)
SCALES = {
    "F_cvd_px_gap": 3, "P_basis_chg_4h": 3, "P_liq_imb_1h": 1, "P_trap_net": 0.05,
    "O_maxpain_pull": 1, "O_flip_dist_atr": 3, "O_gex_norm": 3, "S_ma55_dist": 20, "S_mom_24h": 3,
    "S_mom_7d": 3, "S_naked_poc_pull": 1, "S_pivot_leg": 1, "S_div_active": 1, "E_onchain_nrpl": 3,
}  # fmt: skip


@pytest.fixture(scope="module")
def factors() -> FactorSet:
    return load_factor_set()


def _item(**changes: Any) -> dict[str, Any]:
    item = read_rules("factors_v1.json")["factors"][0]
    return {**item, **changes}


def _set_of(*items: dict[str, Any]) -> dict[str, Any]:
    return {"factor_set_version": "t", "factors": list(items)}


def test_rule_file_matches_the_spec_table_row_by_row(factors: FactorSet) -> None:
    rows = tuple(
        (s.id, s.norm.method, s.norm.window_d, s.history_class, s.prior_sign)
        for s in factors.factors
    )
    assert rows == SPEC_TABLE
    assert factors.factor_set_version == "factors-v1"
    scales = {s.id: s.norm.scale for s in factors.factors if s.norm.scale is not None}
    assert scales == SCALES
    assert all(s.enabled and s.version == 1 for s in factors.factors)


def test_metadata_called_out_by_the_spec(factors: FactorSet) -> None:
    specs = factors.by_id()
    proxies = {s.id for s in factors.factors if s.parity == "proxy"}
    assert proxies == {
        "P_funding_8h", "P_funding_chg_24h", "P_funding_disp", "S_va_pos", "S_naked_poc_pull",
    }  # fmt: skip
    assert [s.id for s in factors.factors if not s.license_cleared] == ["E_stable_chg_7d"]
    assert specs["F_zspot_4h"].norm.same_slot
    assert specs["P_oi_chg_4h"].params.text("oi_venue") == "bybit"
    # 持仓量全仓统一为单边口径：折算系数对所有场所都是 1。
    assert set(specs["P_funding_8h"].params.table("oi_side_factor").values()) == {1.0}
    assert all(not s.seedable for s in factors.factors if s.history_class == "C")
    assert set(FACTOR_FAMILIES) == {s.family for s in factors.factors}


def test_min_n_is_half_of_the_window(factors: FactorSet) -> None:
    for spec in factors.factors:
        default = spec.norm.model_copy(update={"min_n": None}).required_n
        assert spec.norm.required_n == default, spec.id
    assert factors.by_id()["F_zspot_4h"].norm.required_n == 15
    assert factors.by_id()["P_funding_8h"].norm.required_n == 1_095


def test_categories_follow_the_metric_vocabulary(factors: FactorSet) -> None:
    specs = factors.by_id()
    assert specs["S_breakout_state"].categories == BREAKOUT_STATES
    assert specs["S_wave_phase"].categories == WAVE_PHASES
    assert len(BREAKOUT_STATES) == 33
    assert "up.hot.golden.active" in BREAKOUT_STATES


def test_every_metric_is_documented_and_addressable() -> None:
    assert len({m.name for m in METRICS}) == len(METRICS)
    assert all(m.unit and m.time_rule and m.live for m in METRICS)
    assert metric_spec("oi_base:bybit").name == "oi_base"
    assert is_registered("dvol")
    for bad in ("oi_base", "oi_base:kraken", "dvol:binance", "没有"):
        assert not is_registered(bad), bad


@pytest.mark.parametrize(
    ("data", "match"),
    [
        (_set_of(_item(), _item()), "id 重复"),
        (_set_of(_item(params={"metric": "p2.nope"})), "未登记的序列"),
        (_set_of(_item(params={"qqq_metrics": ["qqq_px:okx"]})), "未登记的序列"),
        (_set_of(_item(family="P")), "前缀与族"),
        (_set_of(_item(categories=["a"])), "必须一致"),
        (_set_of(_item(raw_unit="category")), "必须一致"),
        (_set_of(_item(norm={"method": "category"}, raw_unit="category", categories=["a", "a"])),
         "categories 重复"),
        (_set_of(_item(history_class="C")), "不能 seedable"),
        (_set_of(_item(norm={"method": "robust_z"})), "window_d"),
        (_set_of(_item(norm={"method": "z_given", "window_d": 30})), "window_d"),
        (_set_of(_item(norm={"method": "z_given", "min_n": 3})), "min_n"),
        (_set_of(_item(norm={"method": "linear_clip"})), "scale"),
        (_set_of(_item(norm={"method": "pctile", "window_d": 9, "same_slot": True})), "same_slot"),
        (_set_of(_item(unknown=1)), "不符合模型"),
        (_set_of(), "不符合模型"),
    ],
)  # fmt: skip
def test_bad_factor_sets_are_rejected(data: dict[str, Any], match: str) -> None:
    with pytest.raises(RulesError, match=match):
        parse_factor_set(data)


def test_required_n_defaults() -> None:
    assert NormSpec(method="z_given").required_n == 0
    assert NormSpec(method="pctile", window_d=30).required_n == 90
    assert NormSpec(method="robust_z", window_d=30, same_slot=True).required_n == 15
    assert NormSpec(method="robust_z", window_d=30, min_n=7).required_n == 7


def test_raw_result_forces_a_reason_exactly_when_empty() -> None:
    assert RawResult.ok(0.0, coverage=1.0, as_of_ms=5).reason is None
    assert RawResult.category("above", coverage=1.0, as_of_ms=5).cat == "above"
    assert RawResult.missing("no_data").reason == "no_data"
    with pytest.raises(ValueError, match="reason"):
        RawResult(None, None, None, None, None)
    with pytest.raises(ValueError, match="reason"):
        RawResult(1.0, None, 1.0, 1, "no_data")
    with pytest.raises(ValueError, match="同时有值"):
        RawResult(1.0, "x", 1.0, 1, None)
    with pytest.raises(ValueError, match="有限数"):
        RawResult.ok(float("inf"), coverage=1.0, as_of_ms=1)


def test_factor_value_invariants() -> None:
    value = FactorValue("F_x", 1, 0, True, 1.0, None, 0.5, 1.0, 10, 0.0, None, 0)
    short = dataclasses.replace(value, norm=None, reason="short_baseline")
    assert short.raw == 1.0
    assert dataclasses.replace(value, raw=None, norm=None, cat="a").reason is None
    with pytest.raises(ValueError, match="reason"):
        dataclasses.replace(value, norm=None)
    with pytest.raises(ValueError, match="reason"):
        dataclasses.replace(value, reason="no_data")
    with pytest.raises(ValueError, match="norm 必须"):
        dataclasses.replace(value, norm=1.1)


def test_params_give_typed_access_and_never_silent_defaults() -> None:
    params = Params(
        {
            "n": 4,
            "x": 0.5,
            "s": "a",
            "l": ("b", "c"),
            "t": {"k": 1},
            "flag": True,
            "a_metric": "dvol",
        }
    )
    assert (params.num("n"), params.num("x"), params.integer("n")) == (4.0, 0.5, 4)
    assert (params.text("s"), params.texts("l")) == ("a", ("b", "c"))
    assert dict(params.table("t")) == {"k": 1.0}
    assert "flag" in params.keys()  # noqa: SIM118 —— keys() 是方法不是映射协议
    assert list(params.metric_names()) == ["dvol"]
    with pytest.raises(RulesError, match="缺少 'nope'"):
        params.num("nope")
    for call, key in (
        (params.num, "s"), (params.num, "flag"), (params.integer, "x"), (params.text, "n"),
        (params.texts, "s"), (params.table, "n"),
    ):  # fmt: skip
        with pytest.raises(RulesError, match="应为"):
            call(key)
