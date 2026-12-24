"""MarketRow + DeepRow → SqueezeCandidate（纯函数）。"""

import dataclasses
from typing import Any

import pytest

from contract import SqueezeCandidate, SqueezeRules
from squeeze.candidate import Facts, build_candidate, measure, score_facts, trade_url
from squeeze.domain import DeepRow
from squeeze.spells import understated
from squeeze.testing import DAY_MS, make_daily, make_market, make_oi_hist

NOW = 1_800_000_000_000
DAILY = [0.5] * 20 + [0.7, 1.0, 1.3, 1.2, 1.1, 1.0, 1.0, 1.0, 1.0, 1.0]


def _hot_deep(inst_id: str) -> DeepRow:
    return DeepRow(
        exchange="binance",
        inst_id=inst_id,
        oi_usd=15e6,
        oi_hist=make_oi_hist(NOW, 7e6, 10e6, 15e6),
        fr_int_h=4,
        top_ls=1.8,
        glb_ls=0.9,
        taker_bs=1.1,
        klines_1d=make_daily(NOW - NOW % DAY_MS, DAILY),
    )


def test_hot_candidate_is_fully_scored(rules: SqueezeRules) -> None:
    market = make_market(
        sym="HOT",
        chg_24h_pct=5.0,
        vol_24h_usd=100e6,
        funding_pct=-0.06,
        mark_price=0.995,
        index_price=1.0,
    )
    c = build_candidate(market, _hot_deep(market.inst_id), False, rules, updated_ms=NOW)
    assert isinstance(c, SqueezeCandidate)
    assert c.factor_scores.model_dump() == {
        "f1": 32,
        "f2": 10,
        "f3": 26,
        "f4": 18,
        "f5": 12,
        "f6": 16,
    }
    assert c.squeeze_score == 100
    assert (c.stage_code, c.stage_label) == ("STEALTH", "隐蔽蓄力")
    assert (c.oi_m, c.vol_24h_m, c.oi_vol_ratio) == (15.0, 100.0, 0.15)
    assert (c.dd_7d_pct, c.max_3d_30d_pct) == (-23.08, 160.0)
    assert (c.is_dual, c.cross_tag, c.cross_prio, c.peer_score, c.peer_stage) == (
        False,
        None,
        None,
        None,
        None,
    )
    assert (c.updated_ms, c.rule_version, c.taker_bs) == (NOW, "v0.3", 1.1)
    assert len(c.triggers) == 6
    assert c.stage_entered_ms is None  # 纯评分不知道何时进入，由扫描编排填
    assert c.action_hint.startswith(rules.stages[2].action_hint)
    assert SqueezeCandidate.model_validate(c.model_dump()) == c


def test_trigger_hits_carry_the_numbers_behind_the_score(rules: SqueezeRules) -> None:
    """结构化的命中项与文案同源：每个因子各项之和就是该因子得分，数值是判定用的那个。"""
    market = make_market(
        sym="HOT",
        chg_24h_pct=5.0,
        vol_24h_usd=100e6,
        funding_pct=-0.06,
        mark_price=0.995,
        index_price=1.0,
    )
    c = build_candidate(market, _hot_deep(market.inst_id), False, rules, updated_ms=NOW)
    totals = dict.fromkeys(c.factor_scores.model_dump(), 0)
    for hit in c.trigger_hits:
        totals[hit.code.split(".")[0]] += hit.score
    assert totals == c.factor_scores.model_dump()
    values = {hit.code: hit.value for hit in c.trigger_hits}
    assert values["f1.no_spot"] is None  # 没有数值含义
    assert -0.06 in values.values()  # 单期资金费率
    assert c.max_3d_30d_pct in values.values()
    assert len({hit.code for hit in c.trigger_hits}) == len(c.trigger_hits)


def test_missing_deep_data_scores_only_what_is_known(rules: SqueezeRules) -> None:
    market = make_market(sym="BARE", chg_24h_pct=1.0)
    deep = DeepRow(exchange="binance", inst_id=market.inst_id)
    c = build_candidate(market, deep, True, rules, updated_ms=NOW)
    assert c.squeeze_score == 0
    assert c.stage_code == "WATCH"
    assert c.triggers == ("未命中任何因子",)
    assert c.trigger_hits == ()
    assert (c.oi_m, c.funding_pct, c.basis_pct, c.ls_div, c.chg_4h_pct) == (None,) * 5


def test_pure_function_is_deterministic(rules: SqueezeRules) -> None:
    market = make_market(sym="HOT", funding_pct=-0.06)
    deep = _hot_deep(market.inst_id)
    first = build_candidate(market, deep, False, rules, updated_ms=NOW)
    assert build_candidate(market, deep, False, rules, updated_ms=NOW) == first


def test_mismatched_rows_rejected(rules: SqueezeRules) -> None:
    market = make_market(sym="HOT")
    with pytest.raises(ValueError, match="不匹配"):
        build_candidate(market, DeepRow(exchange="okx", inst_id="X"), True, rules, updated_ms=NOW)


def test_trade_urls() -> None:
    assert trade_url("binance", "ZEPHUSDT") == "https://www.binance.com/zh-CN/futures/ZEPHUSDT"
    assert (
        trade_url("okx", "ZEPH-USDT-SWAP")
        == "https://www.okx.com/zh-hans/trade-swap/zeph-usdt-swap"
    )


def test_display_values_are_rounded_and_consistent_with_scoring(rules: SqueezeRules) -> None:
    market = make_market(sym="RND", chg_24h_pct=39.99996, vol_24h_usd=10e6)
    deep = DeepRow(
        exchange="binance",
        inst_id=market.inst_id,
        top_ls=1.5223943758,
        glb_ls=0.94996,
        taker_bs=1.23456789,
    )
    c = build_candidate(market, deep, True, rules, updated_ms=NOW)
    assert (c.chg_24h_pct, c.top_ls, c.glb_ls, c.taker_bs) == (40.0, 1.5224, 0.95, 1.2346)
    assert c.stage_code == "PUMPING"  # 阶段按展示值判定：榜单上看到 40.0 就是暴拉
    assert c.ls_div == 1.6026  # 由原始值相除后再舍入
    assert c.factor_scores.f5 == 8  # glb_ls 展示为 0.95，不满足 < 0.95，不给加分


# ---------------------------------------------------------------- 缺输入的因子


def test_complete_inputs_miss_nothing(rules: SqueezeRules) -> None:
    market = make_market(sym="HOT", funding_pct=-0.06, mark_price=0.995, index_price=1.0)
    c = build_candidate(market, _hot_deep(market.inst_id), False, rules, updated_ms=NOW)
    assert c.missing_factors == ()  # 空元组是「都有」，不是 None 的「不知道」


def test_no_deep_data_misses_every_factor(rules: SqueezeRules) -> None:
    market = make_market(sym="BARE")
    deep = DeepRow(exchange="binance", inst_id=market.inst_id)
    c = build_candidate(market, deep, True, rules, updated_ms=NOW)
    assert c.missing_factors == ("f1", "f2", "f3", "f4", "f5", "f6")


def _without(facts: Facts, name: str) -> Facts:
    changes: dict[str, Any] = {name: None}
    return dataclasses.replace(facts, **changes)


def test_missing_factors_match_what_the_signals_distrust(rules: SqueezeRules) -> None:
    """缺任何一项输入都列出对应因子，并且与「掉档不采信」是同一个判断。"""
    market = make_market(sym="HOT", funding_pct=-0.06, mark_price=0.995, index_price=1.0)
    whole = measure(market, _hot_deep(market.inst_id), False, spot_known=True, now_ms=NOW)
    owner = {
        "fr_int_h": "f1",
        "oi_m": "f2",
        "oi_vol_ratio": "f2",
        "doi_24h_pct": "f3",
        "doi_48h_pct": "f3",
        "funding_pct": "f4",
        "basis_pct": "f4",
        "ls_div": "f5",
        "glb_ls": "f5",
        "max_3d_30d_pct": "f6",
        "dd_7d_pct": "f6",
    }
    inputs = {f.name for f in dataclasses.fields(whole.score_input)} - {"has_spot"}
    assert set(owner) == inputs
    for name, factor in owner.items():
        c = score_facts(_without(whole, name), rules, updated_ms=NOW)
        assert c.missing_factors == (factor,)
        assert understated([c], spot_known=True)
    # 现货清单没取到：一律按有现货算，F1 少了「无现货」那一项。
    blind = dataclasses.replace(whole, spot_known=False, has_spot=True)
    c = score_facts(blind, rules, updated_ms=NOW)
    assert c.missing_factors == ("f1",)
    assert understated([c], spot_known=False)


def test_unused_inputs_do_not_count_as_missing(rules: SqueezeRules) -> None:
    market = make_market(sym="HOT", funding_pct=-0.06, mark_price=0.995, index_price=1.0)
    deep = dataclasses.replace(_hot_deep(market.inst_id), taker_bs=None)
    c = build_candidate(market, deep, False, rules, updated_ms=NOW)
    assert (c.taker_bs, c.chg_4h_pct, c.missing_factors) == (None, None, ())
