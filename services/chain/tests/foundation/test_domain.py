"""领域类型的派生属性与常量、哨兵快照。"""

from __future__ import annotations

import dataclasses

import pytest

from chain import domain
from chain.sentinel import CHAIN_DATA_KINDS, BigTradeWindow, ChainSnapshot, available_kinds
from chain.testing import NOW_MS, make_bar, make_position, make_position_cur, synthetic_address
from contract import CEX_VENUES
from contract.samples import (
    build_cex_positions_block,
    build_hl_positions_block,
    build_liq_est_block,
)


def test_position_side_follows_the_sign() -> None:
    assert make_position(size_base=2.0).side == "long"
    assert make_position(size_base=-2.0).side == "short"


def test_position_cur_size() -> None:
    assert make_position_cur().size_base == 0.0
    assert make_position_cur(position=make_position(size_base=-3.0)).size_base == -3.0


def test_tracked_trade_new_size() -> None:
    trade = domain.HlTrackedTrade(
        1, synthetic_address(0), "BTC", NOW_MS, "sell", "flip", 5.0, 97_000.0, 2.0
    )
    assert trade.new_size_base == -3.0
    assert dataclasses.replace(trade, side="buy").new_size_base == 7.0


def test_bar_helpers() -> None:
    bar = make_bar(NOW_MS, net=2.0)
    assert bar.net_base == pytest.approx(2.0)
    assert bar.typical == pytest.approx(bar.close)
    assert make_bar(NOW_MS, venue="bybit").net_base is None


def test_health_source_names_are_unique_and_cover_every_venue() -> None:
    assert set(domain.CEX_REST_SOURCES) == set(domain.CEX_BIG_SOURCES) == set(CEX_VENUES)
    names = [
        domain.SRC_HL_INFO, domain.SRC_HL_WS, domain.SRC_HL_LEADERBOARD, domain.SRC_MARKET_DB,
        *domain.CEX_REST_SOURCES.values(), *domain.CEX_BIG_SOURCES.values(),
    ]  # fmt: skip
    assert len(set(names)) == len(names)


def test_snapshot_reports_which_data_is_available() -> None:
    window = BigTradeWindow(NOW_MS - 900_000, NOW_MS, ())
    empty = ChainSnapshot(NOW_MS, None, None, None, window, (), 0, None, None, None, 0)
    assert available_kinds(empty) == {"big_trades", "health"}
    full = dataclasses.replace(
        empty,
        hl=build_hl_positions_block(),
        cex=build_cex_positions_block(),
        liq_est=build_liq_est_block(),
    )
    assert available_kinds(full) == set(CHAIN_DATA_KINDS)
