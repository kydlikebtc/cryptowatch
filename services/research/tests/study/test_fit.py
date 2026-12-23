"""定权的判断部分：准入门槛逐条、ICIR 到整数权重、拼出新规则。"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

import pytest

from quant.factors.spec import load_factor_set
from quant.scorer.model import Weight, load_scorer
from research.errors import StudyError
from research.study import _fit_rules, fit
from research.study._fit_rules import fit_rules
from research.study.factors import FactorStudy
from research.study.fit import Screening, allocate_weights, assemble_rules, screen_factors

FACTORS = load_factor_set()
SPECS = FACTORS.by_id()
CORE = tuple(spec.id for spec in FACTORS.factors if spec.history_class == "A")
BASE = load_scorer("scorer_v0_1", FACTORS).rules
SATELLITE = tuple(item for item in BASE.weights if item.layer == "satellite")
UP, DOWN, NEUTRAL = "F_zspot_24h", "P_funding_8h", "O_dvol_pct"
"""先验为正、为负、为 0 的 A 级因子各一个。"""


def study(factor_id: str, ic: float | None = 0.08, **changes: Any) -> FactorStudy:
    """一份默认过关的研究结果。"""
    base = FactorStudy(
        factor_id=factor_id, window_h=24, segment="dev", n=6000, n_eff=1000.0, ic=ic,
        ic_monthly_mean=ic, ic_monthly_std=0.1, icir=None if ic is None else ic * 10,
        t_adj=None if ic is None else 3.0 if ic > 0 else -3.0, p=0.003, fdr_pass=False,
        autocorr_1=0.5, quantiles=(), stability=(),
    )  # fmt: skip
    return replace(base, **changes)


def folds_of(factor_id: str, *ics: float | None) -> tuple[FactorStudy, ...]:
    return tuple(study(factor_id, ic, n=540, n_eff=90.0) for ic in ics)


def screen(
    factor_id: str, pooled: FactorStudy, folds: tuple[FactorStudy, ...] | None = None
) -> Screening:
    """只给一个因子数据，其余因子没有结果。"""
    sign = 1 if (pooled.ic or 0) >= 0 else -1
    votes = folds_of(factor_id, *([0.05 * sign] * 10)) if folds is None else folds
    found = screen_factors({factor_id: votes}, {factor_id: pooled}, FACTORS)
    return next(item for item in found if item.factor_id == factor_id)


# ---------------------------------------------------------------- 筛选
def test_every_core_candidate_gets_a_verdict_in_factor_set_order() -> None:
    found = screen_factors({}, {}, FACTORS)
    assert tuple(item.factor_id for item in found) == CORE
    assert not any(item.passed for item in found)
    assert all(item.reasons and item.sign == 0 and item.icir is None for item in found)


def test_a_clean_factor_passes_with_its_measured_sign() -> None:
    assert screen(UP, study(UP)) == Screening(UP, True, 1, 0.8, ())
    assert screen(DOWN, study(DOWN, -0.08)) == Screening(DOWN, True, -1, -0.8, ())


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"n_eff": 249.9}, "有效样本数 249 低于 250"),
        ({"t_adj": 1.99}, "|t| 1.99 低于 2"),
        ({"t_adj": None, "p": None}, "算不出调整后的 t"),
        ({"icir": None}, "算不出 ICIR"),
        ({"icir": -0.2}, "逐月 IC 均值与整体 IC 方向相反"),
    ],
)
def test_each_pooled_requirement_is_enforced(changes: dict[str, Any], reason: str) -> None:
    found = screen(UP, study(UP, **changes))
    assert not found.passed
    assert len(found.reasons) == 1
    assert reason in found.reasons[0]


@pytest.mark.parametrize(
    ("changes", "expected"), [({"n_eff": 250.0}, True), ({"t_adj": 2.0}, True)]
)
def test_boundaries_are_inclusive(changes: dict[str, Any], expected: bool) -> None:
    assert screen(UP, study(UP, **changes)).passed is expected


def test_wrong_direction_is_refused_even_when_significant() -> None:
    found = screen(UP, study(UP, -0.08))
    assert (found.passed, found.sign) == (False, -1)
    assert found.reasons == ("实测方向为负，与先验方向相反",)


@pytest.mark.parametrize(
    ("same", "opposite", "expected"), [(7, 3, True), (6, 3, False), (2, 1, False), (3, 0, True)]
)
def test_folds_must_agree_on_the_sign(same: int, opposite: int, expected: bool) -> None:
    folds = folds_of(UP, *([0.03] * same), *([-0.03] * opposite))
    found = screen(UP, study(UP), folds)
    assert found.passed is expected
    if not expected:
        assert f"{same + opposite} 个测试窗里 {same} 个" in found.reasons[0]


def test_folds_without_enough_samples_do_not_vote() -> None:
    thin = replace(study(UP, -0.5), n=60, n_eff=10.0)
    empty = replace(study(UP, None), n=0, n_eff=0.0)
    votes = (*folds_of(UP, 0.03, 0.03, 0.03), thin, empty)
    assert screen(UP, study(UP), votes).passed
    few = screen(UP, study(UP), (*folds_of(UP, 0.03, 0.03), thin, empty))
    assert not few.passed
    assert "只有 2 个测试窗" in few.reasons[0]


def test_a_zero_fold_ic_is_not_agreement() -> None:
    folds = folds_of(UP, 0.03, 0.03, 0.0)
    assert not screen(UP, study(UP), folds).passed


def test_factors_without_a_prior_direction_need_the_multiple_testing_pass() -> None:
    refused = screen(NEUTRAL, study(NEUTRAL, -0.08))
    assert not refused.passed
    assert "多重检验" in refused.reasons[0]
    assert screen(NEUTRAL, study(NEUTRAL, -0.08, fdr_pass=True)) == Screening(
        NEUTRAL, True, -1, -0.8, ()
    )


def test_the_multiple_testing_pass_can_be_required_of_everyone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rules = fit_rules()
    strict = rules.model_copy(
        update={"screen": rules.screen.model_copy(update={"fdr_for_all": True})}
    )
    monkeypatch.setattr(fit, "fit_rules", lambda: strict)
    assert "多重检验" in screen(UP, study(UP)).reasons[0]
    assert screen(UP, study(UP, fdr_pass=True)).passed


def test_unlicensed_or_disabled_factors_never_get_weight() -> None:
    unlicensed = next(s.id for s in FACTORS.factors if not s.license_cleared and s.id in CORE)
    found = screen(unlicensed, study(unlicensed))
    assert not found.passed
    assert found.reasons == ("数据许可未确认，线上不计分",)
    off = FACTORS.model_copy(update={"factors": tuple(
        spec.model_copy(update={"enabled": spec.id != UP}) for spec in FACTORS.factors
    )})  # fmt: skip
    (item,) = [
        x for x in screen_factors({UP: folds_of(UP, 0.1, 0.1, 0.1)}, {UP: study(UP)}, off)
        if x.factor_id == UP
    ]  # fmt: skip
    assert item.reasons == ("因子已停用",)


def test_all_reasons_are_listed_not_just_the_first() -> None:
    found = screen(UP, study(UP, -0.01, t_adj=-0.4, n_eff=100.0), folds_of(UP, 0.1, 0.1, -0.1))
    assert len(found.reasons) == 4


# ---------------------------------------------------------------- 定权
def passed(icirs: Mapping[str, float]) -> tuple[Screening, ...]:
    """给出 ICIR 的入选，其余没入选。"""
    return tuple(
        Screening(k, True, 1 if icirs[k] > 0 else -1, icirs[k], ()) if k in icirs
        else Screening(k, False, 0, None, ("没过",))
        for k in CORE
    )  # fmt: skip


MIXED = {
    "F_zspot_24h": 0.6, "F_cb_premium": 0.3, "P_basis_z30": -0.4, "P_funding_8h": -0.5,
    "S_ma55_dist": 0.5, "S_mom_24h": 0.2, "O_dvol_pct": -0.3,
}  # fmt: skip


def test_weights_add_up_and_losers_get_zero() -> None:
    weights = allocate_weights(passed(MIXED), (), FACTORS, BASE.caps, SATELLITE)
    core = {w.factor: w for w in weights if w.layer == "core"}
    assert tuple(w.factor for w in weights) == (*CORE, *(w.factor for w in SATELLITE))
    assert weights[len(CORE) :] == SATELLITE
    assert sum(w.weight for w in core.values()) == 80
    assert sum(w.weight for w in weights) == 100
    assert {k for k, w in core.items() if w.weight > 0} == set(MIXED)
    assert all(core[k].sign == (1 if icir > 0 else -1) for k, icir in MIXED.items())
    assert core["F_zspot_24h"].weight > core["F_cb_premium"].weight


def test_caps_hold_including_what_the_satellite_layer_already_uses() -> None:
    icirs = dict.fromkeys(CORE, 0.01) | dict.fromkeys(
        (k for k in CORE if SPECS[k].family == "S"), 5.0
    )
    weights = allocate_weights(passed(icirs), (), FACTORS, BASE.caps, SATELLITE)
    family: defaultdict[str, int] = defaultdict(int)
    for item in weights:
        family[SPECS[item.factor].family] += item.weight
        assert item.weight <= 20
    # 取整前这一族正好顶到 40；余数小的因子分不到补的那 1 分，所以取整后可能是 39。
    assert family["S"] in {39, 40}
    assert max(family.values()) <= 40


def test_a_cluster_shares_one_seat() -> None:
    alone = {w.factor: w.weight for w in allocate_weights(
        passed(MIXED), (), FACTORS, BASE.caps, SATELLITE)}  # fmt: skip
    clusters = (("S_ma55_dist", "S_mom_24h"),)
    joint = {w.factor: w.weight for w in allocate_weights(
        passed(MIXED), clusters, FACTORS, BASE.caps, SATELLITE)}  # fmt: skip
    assert abs(joint["S_ma55_dist"] - joint["S_mom_24h"]) <= 1
    assert joint["S_ma55_dist"] + joint["S_mom_24h"] < alone["S_ma55_dist"] + alone["S_mom_24h"]


def test_zero_weight_entries_keep_the_prior_direction() -> None:
    weights = {w.factor: w for w in allocate_weights(
        passed({k: v for k, v in MIXED.items() if k != "P_basis_z30"}), (), FACTORS, BASE.caps,
        SATELLITE)}  # fmt: skip
    assert (weights["P_basis_z30"].weight, weights["P_basis_z30"].sign) == (0, -1)


@pytest.mark.parametrize("names", [(), ("F_zspot_24h",), ("F_zspot_24h", "S_ma55_dist")])
def test_too_few_winners_produce_no_version(names: tuple[str, ...]) -> None:
    with pytest.raises(StudyError, match=r"凑不满 80|没有因子入选"):
        allocate_weights(
            passed({k: MIXED[k] for k in names}), (), FACTORS, BASE.caps, SATELLITE
        )  # fmt: skip


# ---------------------------------------------------------------- 拼规则
def test_assembling_changes_only_version_weights_and_provenance() -> None:
    weights = allocate_weights(passed(MIXED), (), FACTORS, BASE.caps, SATELLITE)
    made = assemble_rules(BASE, "scorer_v1_0", weights)
    assert made.scorer_version == "scorer_v1_0"
    assert made.weights == weights
    assert made.status == "experimental"
    assert made.provenance is None
    keep = {"scorer_version", "weights", "provenance", "status"}
    assert made.model_dump(exclude=keep) == BASE.model_dump(exclude=keep)
    assert BASE.scorer_version == "scorer_v0_1"


def test_assembling_from_a_promoted_version_does_not_inherit_its_credentials() -> None:
    promoted = BASE.model_copy(update={"status": "calibrated", "provenance": object()})
    made = assemble_rules(promoted, "scorer_v2_0", (Weight.model_validate(
        {"factor": UP, "weight": 20, "sign": 1, "layer": "core"}),))  # fmt: skip
    assert (made.status, made.provenance) == ("experimental", None)


def test_the_rules_module_is_the_one_patched() -> None:
    """`fit` 直接引用 `fit_rules`，上面的打桩才有效。"""
    assert fit.fit_rules is _fit_rules.fit_rules  # type: ignore[attr-defined]
