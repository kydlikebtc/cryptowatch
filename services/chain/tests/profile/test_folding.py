"""成交明细折成按小时的汇总：从任意整点切开，画像与直接用明细算的一致（P6 规格 4.4）。"""

from __future__ import annotations

import random
from collections.abc import Iterable, Sequence
from dataclasses import astuple, replace

import pytest

from chain.domain import FOLD_HOUR_MS, FillHistory, HlFill, HlFillHour, HlProfile
from chain.profile import build_profile, build_profile_from, fold_hours
from chain.testing import NOW_MS

from .book import DAY, HOUR, MINUTE, RULES, A, Book

H0 = NOW_MS // DAY * DAY - 20 * DAY
"""一个整天的起点，也就是整点。"""


def _fold(fills: Sequence[HlFill], cuts: Iterable[int], since_ms: int = 0) -> FillHistory:
    """像存储那样逐次折叠、再按窗口取出：每次折叠只看得到上一次的汇总与还没折的明细。"""
    history = FillHistory(None, (), tuple(sorted(fills, key=lambda f: (f.ts_ms, f.tid))))
    for cut in cuts:
        due = replace(history, fills=tuple(f for f in history.fills if f.ts_ms < cut))
        rows = fold_hours(due)
        left = tuple(f for f in history.fills if f.ts_ms >= cut)
        history = FillHistory(cut, (*history.hours, *rows), left)
    return replace(
        history,
        hours=tuple(h for h in history.hours if h.hour_ms >= since_ms - HOUR // 2),
        fills=tuple(f for f in history.fills if f.ts_ms >= since_ms),
    )


def _from_fills(fills: Sequence[HlFill], as_of_ms: int, days: int) -> HlProfile:
    """原来的口径：先取整个长窗口的明细，再统计。"""
    loaded = [f for f in fills if as_of_ms - RULES.window_days * DAY <= f.ts_ms < as_of_ms]
    return build_profile(
        A, loaded, window_days=days, as_of_ms=as_of_ms, cursor_ms=as_of_ms, rules=RULES
    )


def _from_history(
    fills: Sequence[HlFill], cuts: Iterable[int], as_of_ms: int, days: int
) -> HlProfile:
    history = _fold(fills, cuts, as_of_ms - RULES.window_days * DAY)
    return build_profile_from(
        A, history, window_days=days, as_of_ms=as_of_ms, cursor_ms=as_of_ms, rules=RULES
    )


def _assert_same(actual: HlProfile, expected: HlProfile) -> None:
    for got, want in zip(astuple(actual), astuple(expected), strict=True):
        assert got == (pytest.approx(want, rel=1e-9, abs=1e-6) if type(want) is float else want)


# ---------------------------------------------------------------- 一行里记了什么


def test_a_row_separates_the_carried_the_inner_and_the_new_round() -> None:
    """14 点带进来一个空头回合，平掉之后做了一个完整回合，又新开了一个多头。"""
    book = (
        Book()
        .trade(-2, H0 + 1, fee_usd=1)
        .trade(2, H0 + HOUR + 1, 50, fee_usd=2, crossed=False)
        .trade(1, H0 + HOUR + 2)
        .trade(-1, H0 + HOUR + 3, -5)
        .trade(3, H0 + HOUR + 4, fee_usd=4)
    )
    price = book.fills[0].price
    first, second = _fold(book.fills, [H0 + 2 * HOUR]).hours
    assert first == HlFillHour("BTC", H0, 1, 2 * price, 0.0, -2.0, tail_pnl_usd=-1)
    assert second == HlFillHour(
        "BTC", H0 + HOUR, 4, 7 * price, 2 * price, 3.0, head="closed", head_pnl_usd=48,
        rounds_n=1, wins_n=0, rounds_pnl_usd=-5, tail_pnl_usd=-4,
    )  # fmt: skip


def test_a_flip_belongs_to_both_rounds() -> None:
    book = Book().trade(1, H0).trade(-4, H0 + HOUR, 100, fee_usd=8)
    row = _fold(book.fills, [H0 + 2 * HOUR]).hours[1]
    assert (row.head, row.head_pnl_usd, row.tail_pnl_usd) == ("closed", 98, -6)
    assert row.end_position_base == -3


def test_a_gap_drops_the_carried_round_and_keeps_its_liquidation() -> None:
    before = Book().trade(4, H0).trade(-1, H0 + 1, 1_000, liq_user=A)
    after = Book(position=-2, first_tid=50).trade(2, H0 + HOUR, 7)
    row = _fold([*before.fills, *after.fills], [H0 + 2 * HOUR]).hours[1]
    assert (row.head, row.head_pnl_usd, row.head_liq) == ("lost", 0, False)
    assert (row.rounds_n, row.rounds_pnl_usd, row.end_position_base) == (1, 7, 0)
    _assert_same(
        _from_history([*before.fills, *after.fills], [H0 + 2 * HOUR], H0 + DAY, 30),
        _from_fills([*before.fills, *after.fills], H0 + DAY, 30),
    )


def test_spot_is_dropped_and_nothing_to_fold_gives_no_rows() -> None:
    spot = Book("@107", first_tid=50).rounds([10], start_ms=H0)
    assert _fold(spot.fills, [H0 + DAY]).hours == ()
    assert fold_hours(FillHistory()) == ()


def test_rows_are_ordered_by_hour_then_symbol() -> None:
    eth = Book("ETH", first_tid=50).trade(1, H0).trade(1, H0 + HOUR)
    btc = Book().trade(1, H0 + HOUR).trade(1, H0 + 2 * HOUR)
    rows = _fold([*eth.fills, *btc.fills], [H0 + DAY]).hours
    keys = [(r.hour_ms, r.symbol) for r in rows]
    assert keys == sorted(keys)
    assert len(keys) == 4


def test_zero_size_fills_only_add_to_the_count() -> None:
    book = Book().trade(1, H0)
    empty = replace(book.fills[0], tid=9, ts_ms=H0 + HOUR, size_base=0.0, start_position_base=1.0)
    row = _fold([*book.fills, empty], [H0 + DAY]).hours[1]
    assert (row.fills_n, row.head, row.end_position_base) == (1, "open", 1.0)
    alone = _fold([empty], [H0 + DAY]).hours[0]
    assert (alone.fills_n, alone.head, alone.end_position_base) == (1, None, 0.0)


# ---------------------------------------------------------------- 窗口从汇总中间切开


def test_round_across_the_window_start_counts_only_the_part_inside() -> None:
    """原来的口径：窗口之前的成交根本没取，这个回合只算起点之后的盈亏，胜负可能因此翻转。"""
    start = H0 + 5 * HOUR
    book = Book().trade(3, H0).trade(-1, H0 + HOUR, 900).trade(-1, start, -20)
    book = book.trade(-1, start + HOUR, -30)
    as_of = start + 30 * DAY
    profile = _from_history(book.fills, [H0 + DAY], as_of, 30)
    assert (profile.rounds_n, profile.win_rate_pct, profile.net_pnl_usd) == (1, 0, -50)
    _assert_same(profile, _from_fills(book.fills, as_of, 30))


@pytest.mark.parametrize(
    ("minutes", "fills_n"),
    [(0, 2), (29, 2), (30, 2), (31, 1), (59, 1), (60, 1)],
)
def test_window_start_snaps_to_the_nearest_hour(minutes: int, fills_n: int) -> None:
    """小时行切不开：起点落在小时中间时按最近的整点算，最多差半小时。"""
    book = Book().trade(1, H0 + 10 * MINUTE).trade(1, H0 + HOUR + 10 * MINUTE)
    as_of = H0 + minutes * MINUTE + 30 * DAY
    assert _from_history(book.fills, [H0 + DAY], as_of, 30).fills_n == fills_n


def test_liquidation_before_the_window_start_is_not_counted() -> None:
    start = H0 + 5 * HOUR
    book = Book().trade(3, H0).trade(-1, H0 + HOUR, -9, liq_user=A).trade(-2, start, 5)
    as_of = start + 30 * DAY
    assert _from_history(book.fills, [H0 + DAY], as_of, 30).liq_n == 0
    assert _from_history(book.fills, [H0 + DAY], as_of - 5 * HOUR, 30).liq_n == 1


def test_open_round_continues_into_the_fills() -> None:
    """折叠点两边是同一个回合：盈亏、强平、方向都要接上；7 天窗口带着起点之前的盈亏。"""
    cut = H0 + 2 * DAY
    book = Book().trade(-5, H0, fee_usd=1).trade(2, H0 + DAY, 40, liq_user=A)
    book = book.trade(3, cut + HOUR, -10)
    fills = book.fills
    for as_of in (cut + 2 * HOUR, H0 + 8 * DAY + HOUR):
        for days in (30, 7):
            _assert_same(_from_history(fills, [cut], as_of, days), _from_fills(fills, as_of, days))
    assert _from_history(fills, [cut], cut + 2 * HOUR, 30).net_pnl_usd == 29


def test_without_a_summary_the_result_is_identical() -> None:
    book = Book().rounds([0.1, -0.2, 0.3] * 9, start_ms=NOW_MS - 5 * DAY)
    for days in (30, 7):
        assert _from_history(book.fills, [], NOW_MS, days) == _from_fills(book.fills, NOW_MS, days)


# ---------------------------------------------------------------- 随机走


def _random_book(rng: random.Random, symbol: str, first_tid: int) -> list[HlFill]:
    """随手买卖：会反手、会归零、偶尔断档、偶尔强平，同一毫秒也会有几笔。"""
    book = Book(symbol, position=rng.choice([0.0, 0.0, 3.0, -2.0]), first_tid=first_tid)
    ts_ms, fills = H0 + rng.randrange(HOUR), []
    for _ in range(rng.randrange(40, 160)):
        size = rng.choice([0.1, 0.5, 1.0, 2.0])
        close = book.position != 0 and rng.random() < 0.2
        delta = -book.position if close else rng.choice([-1, 1]) * size
        book = book.trade(
            delta, ts_ms, round(rng.uniform(-50, 50), 4), fee_usd=round(rng.random(), 4),
            crossed=rng.random() < 0.5, liq_user=A if rng.random() < 0.05 else None,
        )  # fmt: skip
        fills.append(book.fills[-1])
        ts_ms += rng.choice([0, 7, MINUTE, 20 * MINUTE, 3 * HOUR, 11 * HOUR])
        if rng.random() < 0.05:  # 中间丢了一段；丢的不会是同一毫秒里的几笔
            book, ts_ms = replace(book, position=rng.choice([0.0, 1.5, -1.5])), ts_ms + 1
    return fills


def _starts_inside_an_instant(fills: Sequence[HlFill], start_ms: int) -> bool:
    """窗口里某个标的头一毫秒就有好几笔：先后本来就要猜，两种算法知道的不一样，不拿来比。"""
    kept = sorted((f.symbol, f.ts_ms) for f in fills if f.ts_ms >= start_ms)
    firsts = {symbol: next(ts for name, ts in kept if name == symbol) for symbol, _ in kept}
    return any(kept.count(first) > 1 for first in firsts.items())


@pytest.mark.parametrize("seed", range(25))
def test_any_split_gives_the_same_profile(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - 只为可复现
    fills = [
        fill
        for index, symbol in enumerate(("BTC", "ETH", "xyz:GOLD", "PURR/USDC"))
        for fill in _random_book(rng, symbol, 1 + index * 1_000)
    ]
    last = max(f.ts_ms for f in fills)
    days = sorted({H0 + rng.randrange(1, 25) * DAY for _ in range(rng.randrange(1, 6))})
    as_ofs = [H0 + 30 * DAY + hour * HOUR for hour in range((last - H0) // HOUR + 2)]
    for as_of in rng.sample(as_ofs, min(12, len(as_ofs))):
        if not _starts_inside_an_instant(fills, as_of - 30 * DAY):
            _assert_same(_from_history(fills, days, as_of, 30), _from_fills(fills, as_of, 30))
    # 短窗口的起点总在明细里（折叠只到 7 天以前），任意时刻都要对得上。
    as_of = max(days[-1] + 7 * DAY, last) + rng.randrange(HOUR)
    if not _starts_inside_an_instant(fills, as_of - 30 * DAY):
        _assert_same(_from_history(fills, days, as_of, 7), _from_fills(fills, as_of, 7))


def test_hour_constant_matches_the_schema() -> None:
    assert FOLD_HOUR_MS == HOUR
