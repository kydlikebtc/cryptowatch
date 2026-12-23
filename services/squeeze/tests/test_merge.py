"""双所合并与标签优先级。"""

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
) -> SqueezeCandidate:
    market = make_market(exchange, sym, funding_pct=funding)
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
