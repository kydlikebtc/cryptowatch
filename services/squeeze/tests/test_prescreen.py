"""粗筛：成交额门槛 + 任一附加条件，深扫上限。"""

from contract import SqueezeRules
from squeeze.prescreen import select_for_deep
from squeeze.testing import make_market

SPOT = frozenset({"BIG", "MOVE", "NEG", "THIN", "MID", "ZERO"})


def _syms(rows: object) -> list[str]:
    return [r.sym for r in rows]  # type: ignore[attr-defined]


def test_each_condition_admits_a_row(rules: SqueezeRules) -> None:
    rule = rules.prefilter.model_copy(update={"top_vol_rank": 1})
    rows = [
        make_market(sym="BIG", vol_24h_usd=900e6),  # 成交额第 1
        make_market(sym="MOVE", vol_24h_usd=6e6, chg_24h_pct=-8.0),
        make_market(sym="NEG", vol_24h_usd=6e6, funding_pct=-0.005),
        make_market(sym="NOSPOT", vol_24h_usd=6e6),
        make_market(sym="MID", vol_24h_usd=6e6, chg_24h_pct=7.99, funding_pct=-0.0049),
        make_market(sym="THIN", vol_24h_usd=4_999_999.0, chg_24h_pct=30.0, funding_pct=-0.5),
    ]
    picked = select_for_deep(rows, SPOT, rule)
    assert set(_syms(picked)) == {"BIG", "MOVE", "NEG", "NOSPOT"}


def test_volume_boundary_and_no_spot_switch(rules: SqueezeRules) -> None:
    rule = rules.prefilter.model_copy(update={"top_vol_rank": 0, "include_no_spot": False})
    rows = [
        make_market(sym="NOSPOT", vol_24h_usd=6e6),
        make_market(sym="MOVE", vol_24h_usd=5e6, chg_24h_pct=8.0),
    ]
    assert _syms(select_for_deep(rows, SPOT, rule)) == ["MOVE"]


def test_invalid_rows_are_dropped(rules: SqueezeRules) -> None:
    rows = [make_market(sym="ZERO", price=0.0, vol_24h_usd=900e6, chg_24h_pct=50.0)]
    assert select_for_deep(rows, SPOT, rules.prefilter) == ()


def test_limit_prefers_rows_with_specific_conditions(rules: SqueezeRules) -> None:
    rule = rules.prefilter.model_copy(update={"deep_scan_limit": 3, "top_vol_rank": 10})
    rows = [
        make_market(sym="BIG", vol_24h_usd=900e6),
        make_market(sym="MID", vol_24h_usd=800e6),
        make_market(sym="MOVE", vol_24h_usd=6e6, chg_24h_pct=9.0),
        make_market(sym="NEG", vol_24h_usd=7e6, chg_24h_pct=9.0, funding_pct=-0.01),
    ]
    assert _syms(select_for_deep(rows, SPOT, rule)) == ["NEG", "MOVE", "BIG"]
    assert select_for_deep(rows, SPOT, rule.model_copy(update={"deep_scan_limit": 0})) == ()
