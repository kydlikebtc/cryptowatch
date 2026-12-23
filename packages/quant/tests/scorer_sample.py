"""先验等权版评分规则的样例（权重取规格 3.3 表与 5.2 节），供模型校验测试使用。

正式的 `scorer_v0_1.json` 由评分模块交付；这里只证明模型装得下、校验得住规格里的那张表。
"""

from __future__ import annotations

from typing import Any

CORE: dict[str, tuple[int, int]] = {
    "F_zperp_24h": (6, 1),
    "F_zperp_7d": (6, 1),
    "F_zspot_24h": (10, 1),
    "F_zspot_4h": (4, 1),
    "F_spot_perp24": (4, 1),
    "F_taker_ratio_4h": (4, 1),
    "F_cb_premium": (6, 1),
    "P_basis_z30": (6, -1),
    "P_funding_8h": (10, -1),
    "S_ma55_dist": (10, 1),
    "S_mom_24h": (5, 1),
    "S_mom_7d": (5, 1),
    "E_stable_chg_7d": (4, 1),
}
SATELLITE: dict[str, tuple[int, int]] = {
    "P_oi_px_quadrant": (4, 1),
    "O_maxpain_pull": (3, 1),
    "O_flip_dist_atr": (3, 1),
    "S_va_pos": (3, 1),
    "S_naked_poc_pull": (3, 1),
    "E_btc_qqq": (4, 1),
}
CAT_MAPS: dict[str, dict[str, float]] = {
    "P_oi_px_quadrant": {
        "open_long": 1.0,
        "close_short": 0.5,
        "close_long": -0.5,
        "open_short": -1.0,
        "unknown": 0.0,
    },
    "S_va_pos": {"above": 1.0, "inside": 0.0, "below": -1.0},
}


def _weight(factor: str, weight: int, sign: int, layer: str) -> dict[str, Any]:
    item: dict[str, Any] = {"factor": factor, "weight": weight, "sign": sign, "layer": layer}
    if factor in CAT_MAPS:
        item["cat_map"] = CAT_MAPS[factor]
    return item


def scorer_dict(**overrides: Any) -> dict[str, Any]:
    """一份合法的规则字典；`overrides` 覆盖顶层键。每次返回全新的对象。"""
    base: dict[str, Any] = {
        "scorer_version": "scorer_v0_1",
        "status": "experimental",
        "factor_set_version": "factors-v1",
        "target_h": 24,
        "min_coverage": 0.6,
        "tiers": [{"abs_norm_gte": 0.67, "mult": 1.0}, {"abs_norm_gte": 0.33, "mult": 0.5}],
        "weights": [
            *(_weight(f, w, s, "core") for f, (w, s) in CORE.items()),
            *(_weight(f, w, s, "satellite") for f, (w, s) in SATELLITE.items()),
        ],
        "caps": {"single": 20, "family": 40, "satellite_each": 5, "satellite_total": 20},
        "bands": [
            {"code": "strong_bear", "label": "强空", "min_score": -100, "max_score": -50},
            {"code": "bear", "label": "偏空", "min_score": -49, "max_score": -15},
            {"code": "neutral", "label": "中性", "min_score": -14, "max_score": 14},
            {"code": "bull", "label": "偏多", "min_score": 15, "max_score": 49},
            {"code": "strong_bull", "label": "强多", "min_score": 50, "max_score": 100},
        ],
        "conflict": {"factor": "P_funding_8h", "pctile_hi": 90, "pctile_lo": 10},
        "notes": {"base": ["甲"], "shadow": "乙", "proxy": "丙", "unlicensed": "丁"},
        "provenance": None,
    }
    return {**base, **overrides}


def provenance_dict(*, checked: bool = True) -> dict[str, Any]:
    """一份定权出处；`checked=False` 表示没核对过留出集。"""
    holdout = {"checked": True, "ic": 0.05, "t_adj": 2.4, "n_eff": 180}
    return {
        "run_id": "run-1",
        "data_hash": "abc",
        "train_from_ms": 1,
        "train_to_ms": 2,
        "n_bars": 8_760,
        "n_eff": 1_460,
        "hypotheses_tested": 120,
        "holdout": holdout if checked else {"checked": False},
        "generated_ms": 3,
    }
