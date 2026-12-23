"""25Δ 偏度：按 Delta 插值出 25Δ 的 IV，再在剩余时间上插值到 7 日（规格 3.4）。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from market.calc.options import black76_delta, build_options_block
from market.domain import OptionChain, OptionQuote
from market.rules import load_rules
from market.rules.model import OptionsRules

DAY_MS = 86_400_000
NOW = int(datetime(2026, 12, 19, 8, 0, tzinfo=UTC).timestamp() * 1000)
S = 100_000.0
STRIKES = tuple(70_000.0 + 2_500.0 * i for i in range(25))  # 70k … 130k


@pytest.fixture(scope="module")
def rules() -> OptionsRules:
    return load_rules().options


def _smile(expiry_ms: int, call_iv: float, put_iv: float) -> list[OptionQuote]:
    """整条链看涨 IV 恒为 `call_iv`、看跌恒为 `put_iv`（百分数）：25Δ 偏度 = 两者之差。"""
    out: list[OptionQuote] = []
    for strike in STRIKES:
        for kind, iv in (("call", call_iv), ("put", put_iv)):
            out.append(
                OptionQuote(
                    instrument=f"BTC-{expiry_ms}-{strike:.0f}-{kind}",
                    expiry_ms=expiry_ms,
                    strike=strike,
                    kind=kind,  # type: ignore[arg-type]
                    oi_contracts=10.0,
                    contract_size=1.0,
                    mark_iv=iv,
                    underlying_price=S,
                )
            )
    return out


def _chain(quotes: list[OptionQuote]) -> OptionChain:
    ordered = tuple(sorted(quotes, key=lambda q: (q.expiry_ms, q.strike, q.kind)))
    return OptionChain(venue="deribit", symbol="BTC", ts_ms=NOW, index_price=S, quotes=ordered)


def test_single_expiry_flat_smiles(rules: OptionsRules) -> None:
    chain = _chain(_smile(NOW + 7 * DAY_MS, 50.0, 60.0))
    block = build_options_block(chain, None, NOW, rules, "v")
    assert block.skew_25d_7d == pytest.approx(10.0, abs=0.01)


def test_interpolates_between_expiries_around_target(rules: OptionsRules) -> None:
    # 3 日偏度 10、10 日偏度 17 → 7 日 = 10 + (7−3)/(10−3) × 7 = 14；更远的交割日不参与。
    quotes = (
        _smile(NOW + 3 * DAY_MS, 50.0, 60.0)
        + _smile(NOW + 10 * DAY_MS, 50.0, 67.0)
        + _smile(NOW + 40 * DAY_MS, 50.0, 90.0)
    )
    block = build_options_block(_chain(quotes), None, NOW, rules, "v")
    assert block.skew_25d_7d == pytest.approx(14.0, abs=0.01)


def test_only_one_side_of_target_uses_nearest(rules: OptionsRules) -> None:
    longer = _smile(NOW + 20 * DAY_MS, 50.0, 55.0) + _smile(NOW + 50 * DAY_MS, 50.0, 80.0)
    assert build_options_block(_chain(longer), None, NOW, rules, "v").skew_25d_7d == pytest.approx(
        5.0, abs=0.01
    )
    shorter = _smile(NOW + 1 * DAY_MS, 50.0, 48.0) + _smile(NOW + 4 * DAY_MS, 50.0, 46.0)
    assert build_options_block(_chain(shorter), None, NOW, rules, "v").skew_25d_7d == pytest.approx(
        -4.0, abs=0.01
    )


def test_exact_target_expiry_is_used_as_is(rules: OptionsRules) -> None:
    quotes = _smile(NOW + 7 * DAY_MS, 50.0, 58.0) + _smile(NOW + 14 * DAY_MS, 50.0, 70.0)
    assert build_options_block(_chain(quotes), None, NOW, rules, "v").skew_25d_7d == pytest.approx(
        8.0, abs=0.01
    )


def test_iv_interpolated_in_delta_between_bracketing_strikes(rules: OptionsRules) -> None:
    # 看涨 IV 随行权价线性上升：25Δ call 的 IV 应落在夹住 0.25 的两个相邻行权价的 IV 之间，
    # 且等于按 Delta 的线性插值。
    expiry = NOW + 7 * DAY_MS
    t = 7 / 365
    quotes = []
    for q in _smile(expiry, 50.0, 60.0):
        iv = 40.0 + (q.strike - 70_000.0) / 2_500.0 if q.kind == "call" else 60.0
        quotes.append(OptionQuote(q.instrument, q.expiry_ms, q.strike, q.kind, 10.0, 1.0, iv, S))
    calls = sorted((q for q in quotes if q.kind == "call"), key=lambda q: q.strike)
    deltas = [black76_delta(S, q.strike, t, (q.mark_iv or 0) / 100, call=True) for q in calls]
    pair = next(i for i in range(len(calls) - 1) if deltas[i] >= rules.skew_delta >= deltas[i + 1])
    w = (rules.skew_delta - deltas[pair]) / (deltas[pair + 1] - deltas[pair])
    iv_a, iv_b = calls[pair].mark_iv or 0.0, calls[pair + 1].mark_iv or 0.0
    expected_call_iv = iv_a + w * (iv_b - iv_a)
    block = build_options_block(_chain(quotes), None, NOW, rules, "v")
    assert block.skew_25d_7d == pytest.approx(60.0 - expected_call_iv, abs=0.01)


def test_no_bracketing_strikes_gives_null(rules: OptionsRules) -> None:
    # 只有平值附近一个行权价：夹不住 25Δ → null，不外推。
    quotes = [q for q in _smile(NOW + 7 * DAY_MS, 50.0, 60.0) if q.strike == S]
    assert build_options_block(_chain(quotes), None, NOW, rules, "v").skew_25d_7d is None


def test_missing_put_side_gives_null(rules: OptionsRules) -> None:
    quotes = [q for q in _smile(NOW + 7 * DAY_MS, 50.0, 60.0) if q.kind == "call"]
    assert build_options_block(_chain(quotes), None, NOW, rules, "v").skew_25d_7d is None


def test_skew_delta_and_target_come_from_rules(rules: OptionsRules) -> None:
    quotes = _smile(NOW + 3 * DAY_MS, 50.0, 60.0) + _smile(NOW + 10 * DAY_MS, 50.0, 67.0)
    at_three = rules.model_copy(update={"skew_target_days": 3.0})
    assert build_options_block(
        _chain(quotes), None, NOW, at_three, "v"
    ).skew_25d_7d == pytest.approx(10.0, abs=0.01)
