"""options.build_options_block：Max Pain、期权墙、GEX、gamma_flip、偏度、价位（规格 3.4）。"""

from __future__ import annotations

import math
from datetime import UTC, datetime

import pytest

from market.calc.options import black76_gamma, build_options_block
from market.domain import DvolPoint, OptionChain, OptionKind, OptionQuote
from market.rules import load_rules
from market.rules.model import OptionsRules

HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS
YEAR_MS = 365 * DAY_MS
NOW = int(datetime(2026, 12, 19, 8, 0, tzinfo=UTC).timestamp() * 1000)
S = 100_000.0
RULE_VERSION = "market-rules-test"


@pytest.fixture(scope="module")
def rules() -> OptionsRules:
    return load_rules().options


def _q(
    expiry_ms: int,
    strike: float,
    kind: OptionKind,
    oi: float,
    iv: float | None = 50.0,
    *,
    size: float = 1.0,
    forward: float | None = S,
) -> OptionQuote:
    return OptionQuote(
        instrument=f"BTC-{expiry_ms}-{strike:.0f}-{kind[0].upper()}",
        expiry_ms=expiry_ms,
        strike=strike,
        kind=kind,
        oi_contracts=oi,
        contract_size=size,
        mark_iv=iv,
        underlying_price=forward,
    )


def _chain(*quotes: OptionQuote, index: float = S) -> OptionChain:
    ordered = tuple(sorted(quotes, key=lambda q: (q.expiry_ms, q.strike, q.kind)))
    return OptionChain(venue="deribit", symbol="BTC", ts_ms=NOW, index_price=index, quotes=ordered)


# 手算例子（一个交割日，S = 100）：
#   看涨 OI：90→20，100→10，110→5；看跌 OI：90→5，100→10，110→25
#   买方总内在价值：结算在 90 = 10×10 + 20×25 = 600；在 100 = 10×20 + 10×25 = 450；
#   在 110 = 20×20 + 10×10 = 500 → Max Pain = 100。看涨墙 = 90，看跌墙 = 110。
def _hand_quotes(expiry_ms: int, scale: float = 1.0, size: float = 1.0) -> list[OptionQuote]:
    calls = {90.0: 20.0, 100.0: 10.0, 110.0: 5.0}
    puts = {90.0: 5.0, 100.0: 10.0, 110.0: 25.0}
    return [
        _q(expiry_ms, k, "call", oi * scale, size=size, forward=100.0) for k, oi in calls.items()
    ] + [_q(expiry_ms, k, "put", oi * scale, size=size, forward=100.0) for k, oi in puts.items()]


def test_max_pain_walls_and_oi_hand_example(rules: OptionsRules) -> None:
    expiry = NOW + 3 * DAY_MS
    block = build_options_block(
        _chain(*_hand_quotes(expiry), index=100.0), None, NOW, rules, RULE_VERSION
    )
    (row,) = block.expiries
    assert row.expiry == "2026-12-22"
    assert row.rem_h == pytest.approx(72.0)
    assert (row.max_pain, row.call_wall, row.put_wall) == (100.0, 90.0, 110.0)
    assert row.oi_btc == pytest.approx(75.0)
    assert row.oi_share == pytest.approx(1.0)
    assert block.pc_ratio_oi == pytest.approx(40.0 / 35.0, abs=1e-4)
    assert block.underlying == "BTC"
    assert block.rule_version == RULE_VERSION
    assert block.dvol is None


def test_dealer_assumption_comes_from_rules(rules: OptionsRules) -> None:
    custom = rules.model_copy(update={"dealer_assumption": "测试口径"})
    chain = _chain(*_hand_quotes(NOW + DAY_MS), index=100.0)
    assert (
        build_options_block(chain, None, NOW, rules, "v").dealer_assumption
        == rules.dealer_assumption
    )
    assert build_options_block(chain, None, NOW, custom, "v").dealer_assumption == "测试口径"


def test_contract_multiplier_converts_contracts_to_coins(rules: OptionsRules) -> None:
    expiry = NOW + 3 * DAY_MS
    base = build_options_block(_chain(*_hand_quotes(expiry), index=100.0), None, NOW, rules, "v")
    # 张数 ×10、乘数 0.1：币数量不变 → 整个块不变。
    same = build_options_block(
        _chain(*_hand_quotes(expiry, scale=10.0, size=0.1), index=100.0), None, NOW, rules, "v"
    )
    assert same == base
    # 张数不变、乘数 0.1：OI 与 GEX 都缩到 1/10，价位不变。
    tenth = build_options_block(
        _chain(*_hand_quotes(expiry, size=0.1), index=100.0), None, NOW, rules, "v"
    )
    assert tenth.expiries[0].oi_btc == pytest.approx(7.5)
    assert tenth.expiries[0].max_pain == base.expiries[0].max_pain
    big = build_options_block(
        _chain(*_hand_quotes(expiry, scale=1e6), index=100.0), None, NOW, rules, "v"
    )
    big_tenth = build_options_block(
        _chain(*_hand_quotes(expiry, scale=1e6, size=0.1), index=100.0), None, NOW, rules, "v"
    )
    assert big.gex_total_m is not None
    assert big_tenth.gex_total_m is not None
    assert big_tenth.gex_total_m == pytest.approx(big.gex_total_m / 10, rel=1e-3)


def test_gex_units_and_iv_percentage(rules: OptionsRules) -> None:
    # 单个看涨：F = S = K = 100000，T = 1 年，mark_iv = 20（百分数）、OI 1000 币。
    # Γ = φ(0.1) ÷ (100000 × 0.2) = 1.984763e-5；GEX = Γ × 1000 × S² × 0.01 = 1.984763 百万美元。
    expiry = NOW + YEAR_MS
    call = _q(expiry, S, "call", 1000.0, iv=20.0)
    block = build_options_block(_chain(call), None, NOW, rules, "v")
    assert block.gex_total_m == pytest.approx(1.984763, abs=1e-4)
    (point,) = block.gex_profile
    assert point.strike == S
    assert point.gex_m == pytest.approx(1.984763, abs=1e-4)
    row = block.expiries[0]
    assert row.atm_iv == pytest.approx(20.0)  # 输出仍是百分数
    assert row.expected_move_up == pytest.approx(S + S * 0.2, abs=0.01)
    assert row.expected_move_dn == pytest.approx(S - S * 0.2, abs=0.01)
    # 看跌符号相反。
    put = _q(expiry, S, "put", 1000.0, iv=20.0)
    assert build_options_block(_chain(put), None, NOW, rules, "v").gex_total_m == pytest.approx(
        -1.984763, abs=1e-4
    )
    # gex_move_pct 取自规则。
    doubled = rules.model_copy(update={"gex_move_pct": 2.0})
    assert build_options_block(_chain(call), None, NOW, doubled, "v").gex_total_m == pytest.approx(
        2 * 1.984763, abs=1e-4
    )


def test_quotes_without_usable_iv_count_for_oi_but_not_greeks(rules: OptionsRules) -> None:
    expiry = NOW + 30 * DAY_MS
    good = _q(expiry, S, "call", 100.0, iv=50.0)
    no_iv = _q(expiry, 110_000.0, "call", 400.0, iv=None)
    tiny_iv = _q(expiry, 90_000.0, "put", 500.0, iv=rules.min_iv_pct / 2)
    block = build_options_block(_chain(good, no_iv, tiny_iv), None, NOW, rules, "v")
    assert [g.strike for g in block.gex_profile] == [S]
    assert block.expiries[0].oi_btc == pytest.approx(1000.0)
    assert block.expiries[0].call_wall == 110_000.0
    assert block.pc_ratio_oi == pytest.approx(1.0)


def test_missing_forward_falls_back_to_index(rules: OptionsRules) -> None:
    expiry = NOW + YEAR_MS
    with_f = _q(expiry, S, "call", 1000.0, iv=20.0)
    without_f = _q(expiry, S, "call", 1000.0, iv=20.0, forward=None)
    a = build_options_block(_chain(with_f), None, NOW, rules, "v")
    b = build_options_block(_chain(without_f), None, NOW, rules, "v")
    assert a.gex_total_m == b.gex_total_m


def test_expired_quotes_are_dropped_and_expiries_sorted(rules: OptionsRules) -> None:
    quotes = [
        _q(NOW + 40 * DAY_MS, S, "call", 30.0),
        _q(NOW, S, "call", 999.0),  # 正好到期
        _q(NOW - HOUR_MS, S, "put", 999.0),
        _q(NOW + 5 * DAY_MS, S, "put", 10.0),
    ]
    block = build_options_block(_chain(*quotes), DvolPoint("BTC", NOW, 52.3), NOW, rules, "v")
    assert [r.expiry for r in block.expiries] == ["2026-12-24", "2027-01-28"]
    assert [r.oi_share for r in block.expiries] == [pytest.approx(0.25), pytest.approx(0.75)]
    assert block.dvol == 52.3
    assert block.pc_ratio_oi == pytest.approx(10.0 / 30.0, abs=1e-4)


def test_empty_chain_gives_nulls(rules: OptionsRules) -> None:
    block = build_options_block(_chain(), None, NOW, rules, "v")
    assert block.expiries == ()
    assert block.gex_profile == ()
    assert block.levels == ()
    assert block.gex_total_m is None
    assert block.gamma_flip is None
    assert block.skew_25d_7d is None
    assert block.pc_ratio_oi is None


def test_zero_oi_expiry_has_no_pain_or_walls(rules: OptionsRules) -> None:
    quotes = [_q(NOW + DAY_MS, S, "call", 0.0), _q(NOW + DAY_MS, S, "put", 0.0)]
    block = build_options_block(_chain(*quotes), None, NOW, rules, "v")
    (row,) = block.expiries
    assert (row.max_pain, row.call_wall, row.put_wall) == (None, None, None)
    assert row.oi_share == 0.0
    assert block.pc_ratio_oi is None
    assert row.atm_iv == pytest.approx(50.0)


def test_wall_and_pain_ties_prefer_strike_nearest_spot(rules: OptionsRules) -> None:
    expiry = NOW + DAY_MS
    quotes = [
        _q(expiry, 90_000.0, "call", 10.0),
        _q(expiry, 105_000.0, "call", 10.0),
        _q(expiry, 96_000.0, "put", 7.0),
        _q(expiry, 120_000.0, "put", 7.0),
    ]
    (row,) = build_options_block(_chain(*quotes), None, NOW, rules, "v").expiries
    assert row.call_wall == 105_000.0
    assert row.put_wall == 96_000.0


def test_atm_iv_averages_call_and_put_at_strike_nearest_forward(rules: OptionsRules) -> None:
    expiry = NOW + 73 * DAY_MS  # T = 0.2 年
    quotes = [
        _q(expiry, 95_000.0, "call", 1.0, iv=70.0, forward=101_000.0),
        _q(expiry, 100_000.0, "call", 1.0, iv=50.0, forward=101_000.0),
        _q(expiry, 100_000.0, "put", 1.0, iv=54.0, forward=101_000.0),
        _q(expiry, 110_000.0, "put", 1.0, iv=60.0, forward=101_000.0),
    ]
    (row,) = build_options_block(_chain(*quotes), None, NOW, rules, "v").expiries
    assert row.atm_iv == pytest.approx(52.0)
    move = S * 0.52 * math.sqrt(0.2)
    assert row.expected_move_up == pytest.approx(S + move, abs=0.01)
    assert row.expected_move_dn == pytest.approx(S - move, abs=0.01)


def test_expected_move_below_zero_is_null(rules: OptionsRules) -> None:
    expiry = NOW + 4 * YEAR_MS
    (row,) = build_options_block(
        _chain(_q(expiry, S, "call", 1.0, iv=80.0)), None, NOW, rules, "v"
    ).expiries
    assert row.expected_move_dn is None  # S − S×0.8×2 < 0
    assert row.expected_move_up == pytest.approx(S * 2.6, abs=0.01)


def _flip_chain() -> OptionChain:
    expiry = NOW + 14 * DAY_MS
    return _chain(
        _q(expiry, 92_000.0, "put", 5_000.0, iv=60.0),
        _q(expiry, 108_000.0, "call", 5_000.0, iv=60.0),
    )


def test_gamma_flip_lies_between_put_and_call_concentrations(rules: OptionsRules) -> None:
    chain = _flip_chain()
    block = build_options_block(chain, None, NOW, rules, "v")
    assert block.gamma_flip is not None
    # 对称构造（同 OI、同 IV）：翻转点应落在两个行权价之间靠近中间的位置。
    assert 97_000.0 < block.gamma_flip < 103_000.0
    t = 14 / 365

    def net(spot: float) -> float:
        g_call = black76_gamma(spot, 108_000.0, t, 0.6)
        g_put = black76_gamma(spot, 92_000.0, t, 0.6)
        return g_call - g_put

    assert (
        net(block.gamma_flip - rules.flip_grid_step_usd)
        < 0
        < net(block.gamma_flip + rules.flip_grid_step_usd)
    )
    flips = [lv for lv in block.levels if lv.kind == "gamma_flip"]
    assert [(lv.price, lv.expiry, lv.label) for lv in flips] == [
        (block.gamma_flip, None, "Gamma 翻转")
    ]


def test_gamma_flip_is_null_without_sign_change(rules: OptionsRules) -> None:
    expiry = NOW + 14 * DAY_MS
    only_calls = _chain(_q(expiry, 95_000.0, "call", 100.0), _q(expiry, 105_000.0, "call", 100.0))
    block = build_options_block(only_calls, None, NOW, rules, "v")
    assert block.gamma_flip is None
    assert all(lv.kind != "gamma_flip" for lv in block.levels)
    assert block.gex_total_m is not None
    assert block.gex_total_m > 0


def test_gamma_flip_outside_grid_is_null(rules: OptionsRules) -> None:
    narrow = rules.model_copy(update={"flip_grid_range_pct": 1.0})
    expiry = NOW + 14 * DAY_MS
    chain = _chain(
        _q(expiry, 80_000.0, "put", 5_000.0, iv=60.0),
        _q(expiry, 108_000.0, "call", 5_000.0, iv=60.0),
    )
    wide = build_options_block(chain, None, NOW, rules, "v")
    assert wide.gamma_flip is not None
    assert wide.gamma_flip < 99_000.0
    assert build_options_block(chain, None, NOW, narrow, "v").gamma_flip is None


def test_gamma_flip_picks_crossing_nearest_spot(rules: OptionsRules) -> None:
    # 负-正-负 三段：两个翻转点，取离 S 近的那个。
    expiry = NOW + 5 * DAY_MS
    chain = _chain(
        _q(expiry, 90_000.0, "put", 5_000.0, iv=40.0, forward=98_000.0),
        _q(expiry, 99_000.0, "call", 5_000.0, iv=40.0, forward=98_000.0),
        _q(expiry, 112_000.0, "put", 5_000.0, iv=40.0, forward=98_000.0),
        index=98_000.0,
    )
    block = build_options_block(chain, None, NOW, rules, "v")
    assert block.gamma_flip is not None
    assert 90_000.0 < block.gamma_flip < 99_000.0


def test_gex_profile_sums_expiries_per_strike_and_marks_peaks(rules: OptionsRules) -> None:
    near, far = NOW + 7 * DAY_MS, NOW + 60 * DAY_MS
    chain = _chain(
        _q(near, 95_000.0, "put", 3_000.0),
        _q(far, 95_000.0, "put", 1_000.0),
        _q(near, 105_000.0, "call", 2_000.0),
        _q(far, 105_000.0, "call", 2_000.0),
        _q(far, 110_000.0, "call", 100.0),
    )
    block = build_options_block(chain, None, NOW, rules, "v")
    profile = {g.strike: g.gex_m for g in block.gex_profile}
    assert list(profile) == [95_000.0, 105_000.0, 110_000.0]
    assert profile[95_000.0] < 0 < profile[110_000.0] < profile[105_000.0]
    assert block.gex_total_m == pytest.approx(sum(profile.values()), abs=1e-3)
    peaks = {lv.kind: lv.price for lv in block.levels if lv.expiry is None}
    assert peaks["pos_gamma_peak"] == 105_000.0
    assert peaks["neg_gamma_peak"] == 95_000.0


def test_levels_only_for_near_expiries_sorted_desc(rules: OptionsRules) -> None:
    near, far = NOW + 3 * DAY_MS, NOW + 60 * DAY_MS
    chain = _chain(
        _q(near, 95_000.0, "put", 30.0),
        _q(near, 100_000.0, "call", 5.0),
        _q(near, 104_000.0, "call", 20.0),
        _q(far, 80_000.0, "put", 500.0),
        _q(far, 130_000.0, "call", 500.0),
    )
    block = build_options_block(chain, None, NOW, rules, "v")
    prices = [lv.price for lv in block.levels]
    assert prices == sorted(prices, reverse=True)
    with_expiry = [lv for lv in block.levels if lv.expiry is not None]
    assert {lv.expiry for lv in with_expiry} == {"2026-12-22"}
    assert {lv.kind for lv in with_expiry} == {
        "call_wall",
        "put_wall",
        "max_pain",
        "exp_move_up",
        "exp_move_dn",
    }
    labels = {lv.kind: lv.label for lv in with_expiry}
    assert labels["call_wall"] == "看涨墙 12-22"
    assert labels["put_wall"] == "看跌墙 12-22"
    assert labels["max_pain"] == "痛点 12-22"
    assert labels["exp_move_up"] == "预期波动上沿 12-22"
    assert labels["exp_move_dn"] == "预期波动下沿 12-22"
    walls = {lv.kind: lv.price for lv in with_expiry}
    assert (walls["call_wall"], walls["put_wall"]) == (104_000.0, 95_000.0)
    # 窗口取自规则：放宽后远月也出价位。
    wide = rules.model_copy(update={"levels_window_h": 24.0 * 90})
    block2 = build_options_block(chain, None, NOW, wide, "v")
    assert {lv.expiry for lv in block2.levels if lv.expiry} == {"2026-12-22", "2027-02-17"}


def test_inputs_are_not_mutated_and_result_is_deterministic(rules: OptionsRules) -> None:
    chain = _flip_chain()
    before = chain.quotes
    a = build_options_block(chain, None, NOW, rules, "v")
    b = build_options_block(chain, None, NOW, rules, "v")
    assert a == b
    assert chain.quotes is before


def test_bad_strikes_are_dropped_and_same_day_expiries_keep_the_earliest(
    rules: OptionsRules,
) -> None:
    first, second = NOW + 2 * HOUR_MS, NOW + 6 * HOUR_MS  # 同一个 UTC 日期的两个交割时刻
    quotes = [
        _q(first, S, "call", 10.0),
        _q(second, S, "call", 99.0),
        _q(first, 0.0, "put", 50.0),
        _q(first, float("nan"), "put", 50.0),
        _q(first, 95_000.0, "put", -5.0),  # 负 OI 按 0 计
    ]
    block = build_options_block(_chain(*quotes), None, NOW, rules, "v")
    (row,) = block.expiries
    assert row.expiry == "2026-12-19"
    assert row.rem_h == pytest.approx(2.0)
    assert row.oi_btc == pytest.approx(10.0)
    assert row.put_wall is None
