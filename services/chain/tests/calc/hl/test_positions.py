"""一次轮询的落地：最新状态与仓位变化。"""

from __future__ import annotations

import dataclasses

import pytest

from chain.calc.hl import diff_position, to_position_cur
from chain.domain import HlPositionCur
from chain.testing import NOW_MS, make_account, make_position, make_position_cur, synthetic_address


def _cur(size: float, *, ts_ms: int = NOW_MS, liq: float | None = 88_000.0) -> HlPositionCur:
    position = None if size == 0 else make_position(1, size, 96_000.0, liq_price=liq, ts_ms=ts_ms)
    return make_position_cur(1, position, ts_ms=ts_ms, account_value_usd=250_000.0)


def test_position_cur_keeps_the_configured_symbol_and_account_summary() -> None:
    btc = make_position(1, 3.0)
    other = dataclasses.replace(btc, symbol="ETH", size_base=-40.0)
    state = dataclasses.replace(make_account(1, btc), positions=(other, btc), n_positions=5)
    cur = to_position_cur(state, "BTC")
    assert cur.position == btc
    assert (cur.address, cur.symbol, cur.ts_ms) == (synthetic_address(1), "BTC", NOW_MS)
    assert (cur.account_value_usd, cur.total_ntl_usd) == (
        state.account_value_usd,
        state.total_ntl_usd,
    )
    assert (cur.maint_margin_usd, cur.withdrawable_usd, cur.n_positions) == (
        state.maint_margin_usd,
        state.withdrawable_usd,
        5,
    )


def test_position_cur_without_the_symbol_has_no_position() -> None:
    cur = to_position_cur(make_account(1), "BTC")
    assert cur.position is None
    assert cur.size_base == 0


def test_diff_records_before_after_and_observation_context() -> None:
    change = diff_position(_cur(2.0), _cur(5.0, ts_ms=NOW_MS + 60_000), mark_price=97_100.0,
                           cause="trade")  # fmt: skip
    assert change is not None
    assert (change.ts_ms, change.address, change.symbol) == (
        NOW_MS + 60_000, synthetic_address(1), "BTC",
    )  # fmt: skip
    assert (change.prev_size, change.new_size) == (2.0, 5.0)
    assert (change.entry_price, change.liq_price) == (96_000.0, 88_000.0)
    assert (change.mark_price, change.account_value_usd) == (97_100.0, 250_000.0)
    assert change.cause == "trade"


def test_diff_to_flat_has_no_entry_or_liq_price() -> None:
    change = diff_position(_cur(2.0), _cur(0.0), mark_price=97_100.0, cause="poll")
    assert change is not None
    assert (change.new_size, change.entry_price, change.liq_price) == (0.0, None, None)


@pytest.mark.parametrize("prev", [None, _cur(5.0), _cur(5.0 + 5e-10)])
def test_first_sight_and_unchanged_size_are_not_changes(prev: HlPositionCur | None) -> None:
    assert diff_position(prev, _cur(5.0), mark_price=97_100.0, cause="poll") is None
