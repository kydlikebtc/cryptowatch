"""定权报告的脆弱点：临界的、没过多重检验的、因归级才入选的，都要点名。"""

from __future__ import annotations

from quant.factors.spec import load_factor_set_version
from research.study._fit_rules import fit_rules
from research.study._fit_sample import Measured
from research.study._fragility import fragile_points
from research.study._rules import study_rules

V2 = load_factor_set_version("factors-v2")


def test_each_kind_of_weakness_is_named_with_its_number() -> None:
    q = {("V_atr_pct_4h", 24): 0.095, ("P_basis_z30", 24): 0.19, ("S_div_active", 24): 0.019,
         ("F_cvd_px_gap", 24): 0.05}  # fmt: skip
    winners = [name for name, _ in q]
    found = fragile_points(winners, Measured({}, q, {}), 24, V2, fit_rules(), study_rules())
    assert [row["factor_id"] for row in found["borderline"]] == ["V_atr_pct_4h"]
    assert [row["factor_id"] for row in found["failed_fdr"]] == ["P_basis_z30"]
    assert found["promoted_winners"] == ["S_div_active"]
    text = "\n".join(found["sentences"])
    assert "V_atr_pct_4h 的显著性很临界" in text
    assert "q = 0.095" in text
    assert "P_basis_z30 没有通过多重检验（q = 0.190" in text
    assert "因归级规则才成为候选的有：S_div_active" in text


def test_the_grading_disclosure_is_written_even_without_winners() -> None:
    found = fragile_points([], Measured({}, {}, {}), 24, V2, fit_rules(), study_rules())
    assert found["sentences"] == [study_rules().grading.disclosure]
