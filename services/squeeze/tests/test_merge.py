"""双所合并与标签优先级；价格对不上的不配对。"""

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from contract import SqueezeCandidate, SqueezeRules, StageCode
from squeeze.candidate import build_candidate
from squeeze.domain import DeepRow, Exchange
from squeeze.merge import cross_prio, merge_dual
from squeeze.testing import make_market

NOW = 1_800_000_000_000


def _cand(
    rules: SqueezeRules,
    exchange: Exchange,
    sym: str,
    *,
    stage: StageCode = "WATCH",
    funding: float | None = None,
    score: int = 10,
    price: float = 1.0,
) -> SqueezeCandidate:
    market = make_market(exchange, sym, funding_pct=funding, price=price)
    base = build_candidate(
        market, DeepRow(exchange=exchange, inst_id=market.inst_id), True, rules, updated_ms=NOW
    )
    return base.model_copy(update={"stage_code": stage, "squeeze_score": score})


@pytest.mark.parametrize(
    ("stage_a", "stage_b", "fund_a", "fund_b", "expected"),
    [
        ("STEALTH", "PUMPING", None, None, 4),
        ("IGNITE", "IGNITE", -0.05, -0.05, 4),  # 强共振优先于负费共振
        ("STEALTH", "WASHOUT", -0.01, -0.01, 3),
        ("WATCH", "WATCH", -0.01, -0.03, 3),  # 负费共振优先于费率差
        ("WATCH", "WATCH", -0.01, -0.0099, 1),
        ("WATCH", "WATCH", 0.01, -0.01, 2),  # 差值恰为 0.02
        ("WATCH", "WATCH", 0.005, -0.005, 1),
        ("WATCH", "WATCH", 0.03, 0.01, 2),
        ("WATCH", "STEALTH", None, -0.5, 1),
        ("WATCH", "WATCH", None, None, 1),
    ],
)
def test_cross_prio_takes_highest_match(
    rules: SqueezeRules,
    stage_a: StageCode,
    stage_b: StageCode,
    fund_a: float | None,
    fund_b: float | None,
    expected: int,
) -> None:
    a = _cand(rules, "binance", "X", stage=stage_a, funding=fund_a)
    b = _cand(rules, "okx", "X", stage=stage_b, funding=fund_b)
    assert cross_prio(a, b, rules.dual) == expected
    assert cross_prio(b, a, rules.dual) == expected


def test_merge_marks_both_sides_and_builds_rows(rules: SqueezeRules) -> None:
    cands = [
        _cand(rules, "binance", "DUO", stage="STEALTH", funding=-0.03, score=70),
        _cand(rules, "okx", "DUO", stage="IGNITE", funding=-0.01, score=60),
        _cand(rules, "binance", "SOLO", score=90),
        _cand(rules, "okx", "FEE", funding=0.03, score=20),
        _cand(rules, "binance", "FEE", funding=0.0, score=30),
    ]
    merged = merge_dual(cands, rules)

    assert [(c.sym, c.exchange) for c in merged.candidates] == [
        ("SOLO", "binance"),
        ("DUO", "binance"),
        ("DUO", "okx"),
        ("FEE", "binance"),
        ("FEE", "okx"),
    ]
    by_key = {(c.exchange, c.sym): c for c in merged.candidates}
    duo_bn, duo_ok = by_key["binance", "DUO"], by_key["okx", "DUO"]
    assert (duo_bn.is_dual, duo_bn.cross_prio, duo_bn.cross_tag) == (True, 4, "🔥 双所强共振")
    assert (duo_bn.peer_score, duo_bn.peer_stage) == (60, "IGNITE")
    assert (duo_ok.peer_score, duo_ok.peer_stage) == (70, "STEALTH")
    solo = by_key["binance", "SOLO"]
    assert (solo.is_dual, solo.cross_tag, solo.cross_prio, solo.peer_score) == (
        False,
        None,
        None,
        None,
    )

    assert [(d.sym, d.cross_prio) for d in merged.dual] == [("DUO", 4), ("FEE", 2)]
    duo = merged.dual[0]
    assert (duo.binance.squeeze_score, duo.okx.squeeze_score) == (70, 60)
    assert duo.funding_diff_pct == pytest.approx(-0.02)
    assert merged.dual[1].funding_diff_pct == pytest.approx(-0.03)
    assert [d.price_diff_pct for d in merged.dual] == [0.0, 0.0]
    assert merged.unpaired == ()


def test_missing_funding_gives_null_diff(rules: SqueezeRules) -> None:
    merged = merge_dual(
        [_cand(rules, "binance", "N"), _cand(rules, "okx", "N", funding=0.1)], rules
    )
    assert merged.dual[0].funding_diff_pct is None
    assert merged.dual[0].cross_prio == 1


def test_duplicate_symbol_on_one_exchange_pairs_best_score(rules: SqueezeRules) -> None:
    cands = [
        _cand(rules, "binance", "DUP", score=10),
        _cand(rules, "binance", "DUP", score=50).model_copy(update={"inst_id": "DUPUSDC"}),
        _cand(rules, "okx", "DUP", score=33),
    ]
    merged = merge_dual(cands, rules)
    assert len(merged.dual) == 1
    assert merged.dual[0].binance.inst_id == "DUPUSDC"
    assert all(c.is_dual for c in merged.candidates)


# ---------------------------------------------------------------- 价差


def _pair(rules: SqueezeRules, binance: float, okx: float, sym: str = "GAP") -> Any:
    return merge_dual(
        [
            _cand(rules, "binance", sym, stage="STEALTH", price=binance, score=70),
            _cand(rules, "okx", sym, stage="STEALTH", price=okx, score=60),
        ],
        rules,
    )


@pytest.fixture
def init_gap() -> dict[str, Any]:
    """INIT 的真实价格：同一个币、面值都换算成 1 个币，链上充提暂停后两所各走各的价。"""
    path = Path(__file__).parent / "fixtures" / "init_price_gap.json"
    data: dict[str, Any] = json.loads(path.read_text("utf-8"))
    return data


def test_init_is_not_called_a_dual_resonance(
    rules: SqueezeRules, init_gap: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    merged = _pair(rules, init_gap["binance"]["last"], init_gap["okx"]["last"], "INIT")
    assert merged.dual == ()
    for c in merged.candidates:
        assert (c.is_dual, c.cross_tag, c.cross_prio, c.peer_score, c.peer_stage) == (
            False,
            None,
            None,
            None,
            None,
        )
    (row,) = merged.unpaired
    assert (row.sym, row.price_diff_pct) == ("INIT", pytest.approx(30.959, abs=1e-3))
    assert (row.binance.inst_id, row.okx.inst_id) == ("INITUSDT", "INIT-USDT-SWAP")
    (event,) = [r for r in caplog.records if r.getMessage() == "dual_price_mismatch"]
    assert vars(event)["ctx"]["rows"][0]["okx"] == "INIT-USDT-SWAP@0.21768"
    assert event.levelname == "INFO"  # 每轮都会记，不能淹没真正的警告


def test_init_was_the_same_coin_until_transfers_stopped(
    rules: SqueezeRules, init_gap: dict[str, Any]
) -> None:
    """价格对得上的那些天照常配对：阈值认的是脱节，不是这个代号。"""
    paired = {
        day: bool(_pair(rules, close["binance"], close["okx"], "INIT").dual)
        for day, close in init_gap["daily_close"].items()
    }
    assert paired == {
        "2026-12-19": True,
        "2026-12-20": True,
        "2026-12-21": True,
        "2026-12-22": True,
        "2026-12-23": False,
    }


@pytest.mark.parametrize(
    ("okx_price", "paired"),
    [(1.05, True), (1.0500001, False), (0.95, True), (0.9499999, False), (1.0, True)],
)
def test_price_gap_at_the_threshold(rules: SqueezeRules, okx_price: float, paired: bool) -> None:
    at_limit = rules.model_copy(
        update={"dual": rules.dual.model_copy(update={"max_price_diff_pct": 5.0000000001})}
    )  # 1.05 − 1 有浮点误差，阈值略放宽，测的仍是「等于不算超过」
    merged = _pair(at_limit, 1.0, okx_price)
    assert (len(merged.dual), len(merged.unpaired)) == ((1, 0) if paired else (0, 1))


def test_gap_equal_to_the_threshold_still_pairs(rules: SqueezeRules) -> None:
    """25% 能用浮点数准确表示，差值正好等于门槛：只有「超过」才不配对。"""
    quarter = rules.model_copy(
        update={"dual": rules.dual.model_copy(update={"max_price_diff_pct": 25.0})}
    )
    for okx_price in (1.25, 0.75):
        merged = _pair(quarter, 1.0, okx_price)
        assert (len(merged.dual), len(merged.unpaired)) == (1, 0)


def test_published_gap_is_never_below_the_threshold(rules: SqueezeRules) -> None:
    """契约要求每行不小于阈值；舍入后掉到阈值以下的就发原值，不能让整块发不出去。"""
    fine = rules.model_copy(
        update={"dual": rules.dual.model_copy(update={"max_price_diff_pct": 5.00004})}
    )
    (row,) = _pair(fine, 1.0, 1.050000405).unpaired
    assert row.price_diff_pct >= 5.00004
    (rounded,) = _pair(rules, 1.0, 1.0500001).unpaired
    assert rounded.price_diff_pct == 5.0


def test_rules_without_the_threshold_pair_by_name_only(rules: SqueezeRules) -> None:
    old = rules.model_copy(
        update={"dual": rules.dual.model_copy(update={"max_price_diff_pct": None})}
    )
    merged = _pair(old, 1.0, 9.0)
    assert (merged.dual[0].price_diff_pct, merged.unpaired) == (800.0, ())


def test_multiplier_contracts_still_pair(rules: SqueezeRules) -> None:
    binance = _cand(rules, "binance", "PEPE", price=0.004).model_copy(
        update={"inst_id": "1000PEPEUSDT"}
    )
    merged = merge_dual([binance, _cand(rules, "okx", "PEPE", price=0.00000401)], rules)
    assert merged.dual[0].price_diff_pct == 0.25


def test_unpaired_rows_are_sorted_by_gap(rules: SqueezeRules) -> None:
    prices = {"SMALL": 1.06, "HUGE": 0.2, "MID": 1.3, "OK": 1.01}
    cands = [
        c
        for sym, okx_price in prices.items()
        for c in (_cand(rules, "binance", sym), _cand(rules, "okx", sym, price=okx_price))
    ]
    merged = merge_dual(cands, rules)
    assert [r.sym for r in merged.unpaired] == ["HUGE", "MID", "SMALL"]
    assert [d.sym for d in merged.dual] == ["OK"]


def test_second_contract_of_a_symbol_must_match_the_price_itself(rules: SqueezeRules) -> None:
    stray = _cand(rules, "binance", "DUP", score=5, price=3.0).model_copy(
        update={"inst_id": "DUPUSDC"}
    )
    merged = merge_dual(
        [_cand(rules, "binance", "DUP", score=50), stray, _cand(rules, "okx", "DUP")], rules
    )
    assert {c.inst_id: c.is_dual for c in merged.candidates} == {
        "DUPUSDT": True,
        "DUP-USDT-SWAP": True,
        "DUPUSDC": False,
    }
