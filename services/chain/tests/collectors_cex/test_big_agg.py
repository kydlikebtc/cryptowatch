"""大额成交聚合器：母单合并、分档、价格桶、宽限、迟到修订与去重。"""

from __future__ import annotations

import itertools

import pytest

from chain.collectors.cex.big_agg import BigAggConfig, BigTradeAggregator, Print
from chain.domain import BigTradeCell

MIN = 60_000
T0 = 1_798_016_400_000
CFG = BigAggConfig(tiers_usd=(100_000, 500_000, 1_000_000), bin_usd=50, grace_ms=3_000)
_ids = itertools.count()


def _print(ts: int, base: float, *, buy: bool = True, price: float = 50_010.0) -> Print:
    return Print(str(next(_ids)), ts, price, base, buy)


def _agg() -> BigTradeAggregator:
    return BigTradeAggregator("binance", "BTC", CFG)


def _run(*prints: Print, now_ms: int = T0 + MIN + 3_000) -> tuple[BigTradeCell, ...]:
    agg = _agg()
    for item in prints:
        agg.add(item)
    return agg.drain(now_ms)


def test_consecutive_prints_of_one_order_are_merged() -> None:
    """单看都不到 10 万美元，合并后过线。"""
    (cell,) = _run(*(_print(T0 + 5, 0.8) for _ in range(3)))
    assert (cell.open_ms, cell.price_bin, cell.tier, cell.n) == (T0, 50_000, 1, 1)
    assert (cell.buy_base, cell.sell_base) == (2.4, 0)


@pytest.mark.parametrize(
    "other",
    [_print(T0 + 6, 1.5), _print(T0 + 5, 1.5, buy=False)],
    ids=["下一毫秒", "反方向"],
)
def test_different_ms_or_side_is_another_order(other: Print) -> None:
    assert _run(_print(T0 + 5, 1.5), other) == ()


def test_interleaved_side_breaks_the_order() -> None:
    prints = (_print(T0, 1.5), _print(T0, 0.1, buy=False), _print(T0, 1.5))
    assert _run(*prints) == ()


@pytest.mark.parametrize(
    ("usd", "tier"), [(100_000, 1), (499_999, 1), (500_000, 2), (1_000_000, 3), (9e6, 3)]
)
def test_highest_tier_only(usd: float, tier: int) -> None:
    (cell,) = _run(_print(T0, usd / 50_000, price=50_000))
    assert (cell.tier, cell.n) == (tier, 1)


def test_below_first_tier_is_dropped() -> None:
    assert _run(_print(T0, 1.9999, price=50_000)) == ()


def test_average_price_picks_the_bin() -> None:
    (cell,) = _run(_print(T0, 1.0, price=50_049), _print(T0, 3.0, price=50_053))
    assert cell.price_bin == 50_050


def test_cells_accumulate_and_are_sorted() -> None:
    cells = _run(
        _print(T0 + 1, 3.0, price=50_060),
        _print(T0 + 2, 3.0),
        _print(T0 + 3, 4.0, buy=False),
        _print(T0 + 4, 12.0),
    )
    assert [(c.price_bin, c.tier, c.buy_base, c.sell_base, c.n) for c in cells] == [
        (50_000, 1, 3.0, 4.0, 2),
        (50_000, 2, 12.0, 0, 1),
        (50_050, 1, 3.0, 0, 1),
    ]


def test_minute_waits_for_grace_and_is_emitted_once() -> None:
    agg = _agg()
    agg.add(_print(T0 + 59_999, 3.0))
    assert agg.drain(T0 + MIN + 2_999) == ()
    assert len(agg.drain(T0 + MIN + 3_000)) == 1
    assert agg.drain(T0 + MIN + 9_000) == ()


def test_late_order_reissues_cumulative_minute() -> None:
    """存储是覆盖写入：修订必须带上整分钟的累计值，而不是增量。"""
    agg = _agg()
    agg.add(_print(T0, 3.0))
    agg.drain(T0 + MIN + 3_000)
    agg.add(_print(T0 + 100, 4.0))
    (cell,) = agg.drain(T0 + MIN + 10_000)
    assert (cell.buy_base, cell.n) == (7.0, 2)
    assert agg.stats.revised == 1


def test_too_late_is_counted_not_applied() -> None:
    agg = _agg()
    agg.drain(T0 + 10 * MIN)
    agg.add(_print(T0, 30.0))
    assert agg.drain(T0 + 11 * MIN) == ()
    assert agg.stats.late_dropped == 1


def test_duplicate_ids_are_ignored() -> None:
    agg = _agg()
    trade = _print(T0, 3.0)
    for item in (trade, trade):
        agg.add(item)
    (cell,) = agg.drain(T0 + MIN + 3_000)
    assert (cell.buy_base, agg.stats.duplicates) == (3.0, 1)


def test_state_does_not_grow_forever() -> None:
    agg = _agg()
    for minute in range(50):
        agg.add(_print(T0 + minute * MIN, 3.0))
        agg.drain(T0 + (minute + 1) * MIN + 3_000)
    assert len(agg._minutes) <= CFG.revise_minutes + 1
    assert len(agg._seen) <= CFG.revise_minutes + 1


@pytest.mark.parametrize(
    "bad",
    [
        {"tiers_usd": (1, 1, 2)},
        {"tiers_usd": (0, 1, 2)},
        {"bin_usd": 0},
        {"grace_ms": -1},
        {"revise_minutes": 0},
    ],
)
def test_config_is_validated(bad: dict[str, object]) -> None:
    kwargs: dict[str, object] = {"tiers_usd": (1, 2, 3), "bin_usd": 1, **bad}
    with pytest.raises(ValueError, match=r"tiers_usd|聚合参数"):
        BigAggConfig(**kwargs)  # type: ignore[arg-type]
