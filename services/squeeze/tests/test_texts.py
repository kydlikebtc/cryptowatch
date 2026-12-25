"""中文文案：triggers 只列命中的因子；action_hint 随阶段与命中项变化。"""

from contract import SqueezeRules
from squeeze.scoring import ScoreInput, score_all
from squeeze.texts import NO_HIT_TEXT, build_action_hint, build_triggers


def test_triggers_one_line_per_hit_factor(rules: SqueezeRules) -> None:
    inp = ScoreInput(
        has_spot=False,
        fr_int_h=4,
        funding_pct=-0.06,
        basis_pct=-0.5,
        doi_24h_pct=12.0,
        doi_48h_pct=50.0,
    )
    triggers = build_triggers(score_all(inp, rules), rules)
    assert triggers == (
        "盘面结构 +32：本所无现货，费率 4h 一结",
        "OI 暴增 +20：24h/48h 最大增幅 +50.0%",
        "费率与基差 +18：单期费率 -0.0600%，基差 -0.50%",
    )


def test_all_ten_hit_kinds_have_copy(rules: SqueezeRules) -> None:
    inp = ScoreInput(
        has_spot=False,
        fr_int_h=1,
        oi_m=10.0,
        oi_vol_ratio=0.1,
        doi_24h_pct=90.0,
        funding_pct=-0.2,
        basis_pct=-0.5,
        ls_div=2.0,
        glb_ls=0.8,
        max_3d_30d_pct=120.0,
        dd_7d_pct=-20.0,
    )
    triggers = build_triggers(score_all(inp, rules), rules)
    assert len(triggers) == 6
    text = "\n".join(triggers)
    for fragment in ("OI/成交额 0.10", "大户/全体 2.00", "全体多空比 0.80", "3 日最大涨幅 +120.0%"):
        assert fragment in text
    assert "7 日回撤 -20.0%" in text


def test_no_hit_placeholder(rules: SqueezeRules) -> None:
    assert build_triggers(score_all(ScoreInput(has_spot=True), rules), rules) == (NO_HIT_TEXT,)


def test_action_hint_starts_with_stage_copy_and_adds_context(rules: SqueezeRules) -> None:
    plain = score_all(ScoreInput(has_spot=True), rules)
    watch = next(s for s in rules.stages if s.code == "WATCH")
    assert build_action_hint("WATCH", plain, rules) == watch.action_hint

    loaded = score_all(ScoreInput(has_spot=False, funding_pct=-0.06, doi_24h_pct=90.0), rules)
    hint = build_action_hint("STEALTH", loaded, rules)
    stealth = next(s for s in rules.stages if s.code == "STEALTH")
    assert hint.startswith(stealth.action_hint)
    assert hint.endswith(
        "负费率下空头在付费，轧空燃料充足。"
        "本所没有现货，波动可能被放大，仓位从轻。"
        "OI 价值快速上升（含涨价），留意放量时的方向选择。"
    )
    assert hint != build_action_hint("PUMPING", loaded, rules)
