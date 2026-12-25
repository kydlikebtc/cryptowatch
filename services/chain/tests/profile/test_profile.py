"""统计、标签门槛与画像名单。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from chain.domain import HlFill, HlProfile
from chain.profile import build_profile, classify, is_whale, select_targets
from chain.testing import NOW_MS, make_address_row, synthetic_address

from .book import DAY, HOUR, RULES, A, Book, make_profile


def _build(
    fills: tuple[HlFill, ...] | list[HlFill], days: int = 30, as_of: int = NOW_MS
) -> HlProfile:
    return build_profile(
        A, fills, window_days=days, as_of_ms=as_of, cursor_ms=as_of, rules=RULES
    )  # fmt: skip


# ---------------------------------------------------------------- 统计


def test_statistics_of_one_window() -> None:
    book = Book().rounds([100, -40, 0], start_ms=NOW_MS - DAY)
    book = book.trade(1, NOW_MS - 1, price=50_000, crossed=False)
    profile = _build(book.fills)
    volume = 6 * book.fills[0].price + 50_000
    assert profile == make_profile(
        rounds_n=3, win_rate_pct=pytest.approx(100 / 3), net_pnl_usd=60, vlm_usd=volume,
        maker_pct=pytest.approx(100 * 50_000 / volume), fills_n=7, tag="neutral",
    )  # fmt: skip


def test_empty_window_has_no_rates() -> None:
    profile = _build(())
    assert (profile.win_rate_pct, profile.maker_pct, profile.fills_n) == (None, None, 0)
    assert profile.tag == "neutral"


def test_window_edges_and_no_lookahead() -> None:
    start = NOW_MS - 30 * DAY
    book = (
        Book()
        .trade(1, start - 5)
        .trade(-1, start - 1, 1)
        .trade(1, start - 1)
        .trade(-1, start, 2)
        .trade(1, NOW_MS - 2)
        .trade(-1, NOW_MS - 1, 4)
        .trade(1, NOW_MS)
        .trade(-1, NOW_MS + 1, 8)
    )
    profile = _build(book.fills)
    assert (profile.rounds_n, profile.net_pnl_usd, profile.fills_n) == (2, 6, 3)
    # 之后的成交给不给，结果都一样。
    assert _build(book.fills[:6]) == profile


def test_short_window_uses_earlier_fills_only_to_find_the_open() -> None:
    book = Book().trade(1, NOW_MS - 20 * DAY, fee_usd=3).trade(-1, NOW_MS - DAY, 10)
    profile = _build(book.fills, days=7)
    assert (profile.rounds_n, profile.net_pnl_usd, profile.fills_n) == (1, 7, 1)
    assert profile.tag is None


def test_spot_fills_are_not_counted() -> None:
    spot = Book("@107", first_tid=50).rounds([1e6], start_ms=NOW_MS - DAY)
    assert _build(spot.fills) == _build(())


def test_liquidations_are_counted_per_round() -> None:
    old = Book("SOL", first_tid=80).trade(1, NOW_MS - 40 * DAY)
    old = old.trade(-0.5, NOW_MS - 39 * DAY, liq_user=A)
    book = Book().trade(4, NOW_MS - 9 * HOUR)
    for index in range(3):  # 一次强平拆成三笔，仓位还剩 1
        book = book.trade(-1, NOW_MS - 8 * HOUR + index, -10, liq_user=A)
    other = Book("ETH", first_tid=50).trade(1, NOW_MS - HOUR)
    other = other.trade(-1, NOW_MS - 1, -5, liq_user=A)
    profile = _build([*old.fills, *book.fills, *other.fills])
    assert (profile.rounds_n, profile.liq_n) == (1, 2)
    assert profile.tag == "weak"


# ---------------------------------------------------------------- 标签

SMART: dict[str, Any] = {"rounds_n": 10, "win_rate_pct": 60.0, "net_pnl_usd": 100_000.0}
WEAK: dict[str, Any] = {"rounds_n": 10, "win_rate_pct": 40.0, "net_pnl_usd": -50_000.0}


@pytest.mark.parametrize(
    ("fields", "tag"),
    [
        ({"fills_n": 10_000}, "mm"),
        ({"fills_n": 9_999}, "neutral"),
        ({"maker_pct": 80.0, "rounds_n": 200}, "mm"),
        ({"maker_pct": 79.9, "rounds_n": 200}, "neutral"),
        ({"maker_pct": 80.0, "rounds_n": 199}, "neutral"),
        ({**SMART, "fills_n": 10_000}, "mm"),
        (SMART, "smart"),
        ({**SMART, "rounds_n": 9}, "neutral"),
        ({**SMART, "win_rate_pct": 59.9}, "neutral"),
        ({**SMART, "win_rate_pct": None}, "neutral"),
        ({**SMART, "net_pnl_usd": 99_999.0}, "neutral"),
        ({**SMART, "liq_n": 1}, "neutral"),
        ({**SMART, "liq_n": 2}, "weak"),
        (WEAK, "weak"),
        ({**WEAK, "rounds_n": 9}, "neutral"),
        ({**WEAK, "win_rate_pct": 40.1}, "neutral"),
        ({**WEAK, "net_pnl_usd": -49_999.0}, "neutral"),
        ({"liq_n": 2}, "weak"),
        ({"liq_n": 1}, "neutral"),
    ],
)
def test_tag_thresholds(fields: dict[str, Any], tag: str) -> None:
    assert classify(make_profile(**fields), RULES) == tag


def test_only_the_long_window_is_tagged() -> None:
    book = Book().rounds([20_000] * 10, start_ms=NOW_MS - DAY)
    assert _build(book.fills).tag == "smart"
    assert _build(book.fills, days=7).tag is None


@pytest.mark.parametrize(
    ("ntl", "whale"), [(None, False), (9_999_999.0, False), (10_000_000.0, True)]
)
def test_whale_flag(ntl: float | None, whale: bool) -> None:
    assert is_whale(ntl, RULES) is whale


# ---------------------------------------------------------------- 名单


def _addr(index: int) -> str:
    return synthetic_address(index)


def test_candidates_are_the_hot_layer_and_both_ends_of_the_leaderboard() -> None:
    select = RULES.select.model_copy(update={"leaderboard_top_n": 2, "leaderboard_bottom_n": 1})
    rules = RULES.model_copy(update={"select": select})
    rows = [
        make_address_row(1, tier="hot"),
        make_address_row(2, tier="cold", month_pnl_usd=9e5),
        make_address_row(3, tier="cold", month_pnl_usd=8e5),
        make_address_row(4, tier="cold", month_pnl_usd=7e5),
        make_address_row(5, tier="tail", month_pnl_usd=-9e5),
        make_address_row(6, tier="tail", month_pnl_usd=-8e5),
        make_address_row(7, tier="warm"),
        make_address_row(8, tier="cold", month_pnl_usd=0.0),
    ]
    assert set(select_targets(rows, (), NOW_MS, rules)) == {_addr(i) for i in (1, 2, 3, 5)}


def test_followed_tags_stay_candidates_after_closing() -> None:
    """平了仓又不在排行榜两端的：常盈利 / 常亏损的照样刷新，否则再开仓时报的是几周前的标签。"""
    rows = [
        make_address_row(1, tier="tail", tag="smart", btc_ntl_usd=0.0),
        make_address_row(2, tier="cold", tag="weak", btc_ntl_usd=None),
        make_address_row(3, tier="tail", tag="neutral"),
        make_address_row(4, tier="tail", tag="mm"),
        make_address_row(5, tier="tail"),
    ]
    old = [make_profile(_addr(i), as_of_ms=NOW_MS - (24 + i) * HOUR) for i in range(1, 5)]
    assert select_targets(rows, old, NOW_MS, RULES) == (_addr(2), _addr(1))
    fresh = [make_profile(_addr(i), as_of_ms=NOW_MS - HOUR) for i in range(1, 5)]
    assert select_targets(rows, fresh, NOW_MS, RULES) == (), "没超期的照样不排"


def test_small_leaderboard_ends_do_not_mix_signs() -> None:
    rows = [make_address_row(1, tier="cold", month_pnl_usd=5.0), make_address_row(2, tier="cold")]
    assert select_targets(rows, (), NOW_MS, RULES) == (_addr(1),)


def test_never_profiled_first_then_the_stalest() -> None:
    ntl = {1: 5e6, 2: None, 3: 2e7, 4: 1e6, 5: 1e6, 6: 9e7, 7: 9e7}
    rows = [make_address_row(i, btc_ntl_usd=value) for i, value in ntl.items()]
    limit = NOW_MS - 24 * HOUR
    profiles = [
        make_profile(_addr(4), as_of_ms=limit - 1),
        make_profile(_addr(5), as_of_ms=limit - HOUR),
        make_profile(_addr(6), as_of_ms=limit),  # 刚好 24 小时，不算超过
        make_profile(_addr(7), as_of_ms=NOW_MS - HOUR, rule_version="old"),
        make_profile(_addr(1), window_days=7),  # 只有短窗口的不算画过
        make_profile(_addr(99), as_of_ms=0),  # 已经不是候选
    ]
    expected = tuple(_addr(i) for i in (3, 1, 2, 5, 4, 7))
    assert select_targets(rows, profiles, NOW_MS, RULES) == expected
    assert select_targets(rows[::-1], profiles[::-1], NOW_MS, RULES) == expected


def test_list_is_capped() -> None:
    rules = RULES.model_copy(
        update={"select": RULES.select.model_copy(update={"max_addresses": 3})}
    )
    rows = [make_address_row(i, btc_ntl_usd=float(i)) for i in range(10)]
    assert select_targets(rows, (), NOW_MS, rules) == (_addr(9), _addr(8), _addr(7))


def test_profile_is_immutable_input() -> None:
    profile = make_profile(**SMART)
    assert classify(replace(profile), RULES) == classify(profile, RULES)
