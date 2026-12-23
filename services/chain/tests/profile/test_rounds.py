"""回合切分：反手、部分平仓、起始仓位非零、明细被截断或中间断档、同一毫秒乱序。"""

from __future__ import annotations

import itertools
import random

import pytest

from chain.domain import HlFill
from chain.profile import Round, is_perp_fill, split_rounds
from chain.testing import NOW_MS, make_fill, synthetic_address

from .book import MINUTE, A, Book

T = NOW_MS


def test_open_add_reduce_close_is_one_round() -> None:
    book = (
        Book()
        .trade(1, T, fee_usd=2)
        .trade(2, T + 1, fee_usd=4)
        .trade(-1, T + 2, 50, fee_usd=1)
        .trade(-2, T + 3, 100, fee_usd=3)
    )
    assert split_rounds(book.fills) == (Round("BTC", "long", T, T + 3, 140, 4, False),)


def test_short_round() -> None:
    book = Book().trade(-3, T).trade(1, T + 1, 5).trade(2, T + 2, -20)
    assert split_rounds(book.fills) == (Round("BTC", "short", T, T + 2, -15, 3, False),)


def test_flip_ends_one_round_and_starts_another() -> None:
    book = (
        Book()
        .trade(1, T, fee_usd=1)
        .trade(-4, T + 1, 100, fee_usd=8)  # 平 1 开 3：手续费按 1 : 3 分
        .trade(3, T + 2, -30, fee_usd=3)
    )
    assert split_rounds(book.fills) == (
        Round("BTC", "long", T, T + 1, 100 - 1 - 2, 2, False),
        Round("BTC", "short", T + 1, T + 2, -30 - 6 - 3, 2, False),
    )


def test_repeated_flips_conserve_total_pnl_and_fees() -> None:
    book = Book().trade(1, T, fee_usd=0.7)
    for index in range(1, 8):
        book = book.trade(-2 if index % 2 else 2, T + index, index * 10.0, fee_usd=1.3)
    book = book.trade(1, T + 8, 5, fee_usd=0.7)
    rounds = split_rounds(book.fills)
    assert [r.side for r in rounds] == ["long", "short"] * 4
    expected = sum(f.closed_pnl_usd - (f.fee_usd or 0) for f in book.fills)
    assert sum(r.net_pnl_usd for r in rounds) == pytest.approx(expected)


def test_unfinished_round_is_not_reported() -> None:
    assert split_rounds(Book().trade(2, T).trade(-1, T + 1, 9).fills) == ()
    assert split_rounds(()) == ()


def test_position_held_before_the_window_has_no_known_open() -> None:
    book = Book(position=5).trade(1, T).trade(-6, T + 1, 70)
    assert split_rounds(book.fills) == (Round("BTC", "long", None, T + 1, 70, 2, False),)
    flipped = Book(position=-5).trade(7, T, 40).trade(-2, T + 1, 1)
    first, second = split_rounds(flipped.fills)
    assert (first.side, first.open_ms, first.net_pnl_usd) == ("short", None, 40)
    assert (second.side, second.open_ms, second.net_pnl_usd) == ("long", T, 1)


def test_truncated_history_starts_mid_round() -> None:
    whole = Book().rounds([10, 20, 30], start_ms=T)
    full = split_rounds(whole.fills)
    cut = split_rounds(whole.fills[3:])  # 只剩第二个回合的平仓往后
    assert [r.close_ms for r in cut] == [r.close_ms for r in full[1:]]
    assert [r.net_pnl_usd for r in cut] == [20, 30]
    assert [r.open_ms for r in cut] == [None, full[2].open_ms]


@pytest.mark.parametrize(
    ("later", "expected"),
    [
        (Book().trade(3, T + 9).trade(-3, T + 10, 7), [("long", T + 9, 7)]),
        (Book(position=-2).trade(2, T + 9, 7), [("short", None, 7)]),
    ],
    ids=["缺口后从零开始", "缺口后方向相反"],
)
def test_round_that_ended_inside_a_gap_is_dropped(
    later: Book, expected: list[tuple[str, int | None, float]]
) -> None:
    before = Book().trade(4, T).trade(-1, T + 1, 1_000)
    rounds = split_rounds([*before.fills, *later.fills])
    assert [(r.side, r.open_ms, r.net_pnl_usd) for r in rounds] == expected


def test_same_direction_after_a_gap_continues_the_round() -> None:
    before = Book().trade(4, T)
    after = Book(position=1.5, first_tid=50).trade(-1.5, T + 9, 7)
    assert split_rounds([*before.fills, *after.fills]) == (
        Round("BTC", "long", T, T + 9, 7, 2, False),
    )


def test_decimal_sizes_come_back_to_exactly_zero() -> None:
    rows = [(0.1, 0.0), (0.2, 0.1), (-0.3, 0.3)]
    fills = [
        make_fill(0, i, "buy" if d > 0 else "sell", abs(d), start, ts_ms=T + i, fee_usd=0)
        for i, (d, start) in enumerate(rows)
    ]
    assert len(split_rounds(fills)) == 1
    huge = Book("kPEPE").trade(123_456_789_012.0, T).trade(-123_456_789_011.0, T + 1)
    assert split_rounds(huge.fills) == ()
    assert len(split_rounds(huge.trade(-1, T + 2).fills)) == 1


def _same_ms(*moves: tuple[float, float]) -> list[HlFill]:
    """同一毫秒的几笔（起始仓位，变动），`tid` 由调用方打乱。"""
    return [
        make_fill(0, i, "buy" if delta > 0 else "sell", abs(delta), start, ts_ms=T, fee_usd=0)
        for i, (start, delta) in enumerate(moves)
    ]


@pytest.mark.parametrize(
    "moves",
    [
        [(0, 1), (1, 2), (3, -3)],
        [(0, 1), (1, -1), (0, 2), (2, -2)],
        [(0, 2), (2, -2), (0, 1)],
        [(2, -2), (0, -1), (-1, 3), (2, -1)],
    ],
)
def test_fills_in_one_millisecond_are_ordered_by_position(
    moves: list[tuple[float, float]],
) -> None:
    fills = _same_ms(*moves)
    reference = [
        make_fill(0, i, f.side, f.size_base, f.start_position_base, ts_ms=T + i, fee_usd=0)
        for i, f in enumerate(fills)
    ]
    wanted = [(r.side, r.fills_n) for r in split_rounds(reference)]
    for order in itertools.permutations(range(len(fills))):
        shuffled = [
            make_fill(0, tid, f.side, f.size_base, f.start_position_base, ts_ms=T, fee_usd=0)
            for tid, f in zip(order, fills, strict=True)
        ]
        got = [(r.side, r.fills_n) for r in split_rounds(shuffled)]
        assert sorted(got) == sorted(wanted)


def test_position_order_continues_from_the_previous_millisecond() -> None:
    before = make_fill(0, 9, "buy", 1, 0, ts_ms=T - 1, fee_usd=0)
    # 1 → 0 → 1：接着上一毫秒的仓位 1，先平后开；只看这两笔分不出先后。
    pair = [
        make_fill(0, 1, "buy", 1, 0, ts_ms=T, fee_usd=0),
        make_fill(0, 2, "sell", 1, 1, ts_ms=T, fee_usd=0, closed_pnl_usd=8),
    ]
    assert split_rounds([before, *pair]) == (Round("BTC", "long", T - 1, T, 8, 2, False),)


def test_unlinkable_fills_in_one_millisecond_fall_back_to_tid() -> None:
    fills = _same_ms((5, 1), (9, 1))
    assert split_rounds(fills) == split_rounds(fills[::-1]) == ()


def test_input_order_does_not_matter_and_symbols_are_independent() -> None:
    btc = Book().rounds([1, 2, 3], start_ms=T)
    eth = Book("ETH", first_tid=100).rounds([4, 5], start_ms=T)
    fills = [*btc.fills, *eth.fills]
    expected = split_rounds(fills)
    assert [(r.symbol, r.net_pnl_usd) for r in expected] == [
        ("BTC", 1), ("ETH", 4), ("BTC", 2), ("ETH", 5), ("BTC", 3),
    ]  # fmt: skip
    random.Random(7).shuffle(fills)  # noqa: S311
    assert split_rounds(fills) == expected


def test_missing_fee_counts_as_zero() -> None:
    book = Book().trade(1, T, fee_usd=None).trade(-1, T + 1, 10, fee_usd=None)
    assert split_rounds(book.fills)[0].net_pnl_usd == 10


def test_only_own_liquidation_marks_the_round() -> None:
    other = synthetic_address(9)
    own = Book().trade(1, T).trade(-1, T + 1, -5, liq_user=A, liq_method="market")
    counterparty = Book("ETH").trade(1, T).trade(-1, T + 1, 5, liq_user=other)
    assert [r.liquidated for r in split_rounds([*own.fills, *counterparty.fills])] == [True, False]


def test_flip_after_a_liquidation_does_not_taint_the_new_round() -> None:
    book = Book().trade(4, T).trade(-1, T + 1, -5, liq_user=A).trade(-5, T + 2).trade(2, T + 3)
    assert [r.liquidated for r in split_rounds(book.fills)] == [True, False]


def test_zero_size_fill_is_ignored() -> None:
    fills = [make_fill(0, 1, "buy", 0, 0, ts_ms=T), *Book().rounds([3], start_ms=T + 1).fills]
    assert [r.fills_n for r in split_rounds(fills)] == [2]


@pytest.mark.parametrize(
    ("symbol", "perp"),
    [("BTC", True), ("kPEPE", True), ("xyz:XYZ100", True), ("@107", False), ("PURR/USDC", False),
     ("#1230", False), ("+1230", False)],
)  # fmt: skip
def test_spot_is_recognised_by_its_name(symbol: str, perp: bool) -> None:
    book = Book(symbol).trade(1, T).trade(-1, T + MINUTE, 5)
    assert is_perp_fill(book.fills[0]) is perp
    assert len(split_rounds(book.fills)) == int(perp)


def test_random_walks_conserve_pnl_when_nothing_is_missing() -> None:
    rng = random.Random(20260101)  # noqa: S311
    for _ in range(30):
        book = Book()
        for index in range(60):
            delta = rng.choice([-1, 1]) * rng.randint(1, 40) / 100
            book = book.trade(
                delta, T + index // 3, rng.uniform(-50, 50), fee_usd=rng.random(),
                tid=rng.getrandbits(50),
            )  # fmt: skip
        if book.position:
            book = book.trade(-book.position, T + 99, 1.0)
        rounds = split_rounds(book.fills)
        expected = sum(f.closed_pnl_usd - (f.fee_usd or 0) for f in book.fills)
        assert sum(r.net_pnl_usd for r in rounds) == pytest.approx(expected)
        assert all(r.open_ms is not None and r.open_ms <= r.close_ms for r in rounds)
