"""逐户持仓层的表：幂等、左闭右开、升序、可空字段原样往返。"""

from __future__ import annotations

import dataclasses

import pytest

from chain import domain as d
from chain.ports import ChainStore
from chain.storage.repo import ChainRepo
from chain.testing import (
    NOW_MS,
    make_address_row,
    make_fill,
    make_position,
    make_position_cur,
    synthetic_address,
)

T0, T1, T2 = NOW_MS, NOW_MS + 60_000, NOW_MS + 120_000
A, B = sorted((synthetic_address(1), synthetic_address(2)))


def _full_address() -> d.HlAddress:
    return make_address_row(
        1, tier="warm", pinned=True, last_polled_ms=T1, last_ok_ms=T0, fail_count=2,
        suspended_until_ms=T2, btc_size=-3.5, btc_ntl_usd=3.4e5, account_value_usd=1e6,
        month_pnl_usd=-2e4, month_roi_pct=-1.5, month_vlm_usd=3e7, tag="weak", is_whale=True,
        tag_version="profiles-1.0",
    )  # fmt: skip


def test_addresses_round_trip_and_overwrite_whole_row(store: ChainStore) -> None:
    full, bare = _full_address(), make_address_row(2)
    assert store.upsert_addresses([full, bare]) == 2
    assert store.addresses() == tuple(sorted((full, bare), key=lambda r: r.address))
    # 整行覆盖：新行里为 None 的字段也要盖掉旧值，不做字段级合并
    blank = make_address_row(1, tier="cold")
    assert store.upsert_addresses([blank]) == 1
    assert next(r for r in store.addresses() if r.address == full.address) == blank


def test_empty_writes_are_no_ops(store: ChainStore) -> None:
    assert store.upsert_addresses([]) == 0
    assert store.upsert_positions([]) == 0
    assert store.insert_position_changes([]) == 0
    assert store.upsert_fills([]) == 0
    assert store.addresses() == ()
    assert store.positions("BTC") == ()


def test_positions_keep_only_the_latest_and_a_row_when_cleared(store: ChainStore) -> None:
    held = make_position_cur(1, make_position(1, -4.0, 95_000.0, liq_price=120_000.0))
    no_liq = make_position_cur(2, make_position(2, 6.0))
    store.upsert_positions([held, no_liq])
    assert store.positions("BTC") == tuple(sorted((held, no_liq), key=lambda r: r.address))
    later = dataclasses.replace(
        held, ts_ms=T1, position=make_position(1, -2.0, ts_ms=T1, liq_price=None)
    )
    store.upsert_positions([later])
    cleared = make_position_cur(2, ts_ms=T1)
    store.upsert_positions([cleared])
    rows = {r.address: r for r in store.positions("BTC")}
    assert rows == {later.address: later, cleared.address: cleared}
    assert rows[cleared.address].size_base == 0.0
    assert store.positions("ETH") == ()


def test_isolated_margin_mode_survives(store: ChainStore) -> None:
    position = dataclasses.replace(make_position(1), margin_mode="isolated", leverage=3.0)
    store.upsert_positions([make_position_cur(1, position)])
    (row,) = store.positions("BTC")
    assert row.position == position


def test_position_changes_window_and_order(store: ChainStore) -> None:
    first = d.HlPositionChange(T0, B, "BTC", 0.0, 1.0, 97_000.0, 88_000.0, 97_010.0, 5e5, "trade")
    same_ms = dataclasses.replace(first, address=A, cause="poll")
    closed = d.HlPositionChange(T1, A, "BTC", 1.0, 0.0, None, None, 97_050.0, None, "liq")
    other = dataclasses.replace(first, symbol="ETH")
    assert store.insert_position_changes([closed, first, same_ms, other]) == 4
    assert store.insert_position_changes([first]) == 1  # 重复写幂等
    assert store.position_changes("BTC", T0, T2) == (same_ms, first, closed)
    assert store.position_changes("BTC", T0, T1) == (same_ms, first), "左闭右开"
    assert store.position_changes("BTC", T1, T1) == ()


def test_unchanged_sizes_are_never_stored(
    repo: ChainRepo, caplog: pytest.LogCaptureFixture
) -> None:
    """规格 5.4：只存变化量。调用方误传了没有变化的行，丢弃并留日志。"""
    noop = d.HlPositionChange(T0, A, "BTC", 2.0, 2.0, 97_000.0, None, 97_000.0, None, "poll")
    real = dataclasses.replace(noop, new_size=3.0)
    with caplog.at_level("WARNING"):
        assert repo.insert_position_changes([noop]) == 0
        assert repo.insert_position_changes([noop, dataclasses.replace(real, ts_ms=T1)]) == 1
    assert [c.new_size for c in repo.position_changes("BTC", T0, T2)] == [3.0]
    assert "position_change_noop_skipped" in caplog.text


def test_agg_samples(store: ChainStore) -> None:
    full = d.HlAggSample(T0, "BTC", 10.0, 8.0, 3, 80.0, 97_000.0, 30_000.0)
    blind = d.HlAggSample(T1, "BTC", 10.0, 8.0, 3, None, None, None)
    store.insert_agg_sample(blind)
    store.insert_agg_sample(full)
    store.insert_agg_sample(dataclasses.replace(full, symbol="ETH"))
    assert store.agg_samples("BTC", T0, T2) == (full, blind)
    assert store.agg_samples("BTC", T0, T1) == (full,)


def test_tracked_trades_order_by_time_then_tid_then_address(store: ChainStore) -> None:
    base = d.HlTrackedTrade(9, B, "BTC", T0, "buy", "open", 1.25, 97_000.0, 0.0)
    peer = dataclasses.replace(base, address=A, side="sell", action="reduce", prev_size_base=4.0)
    earlier_tid = dataclasses.replace(base, tid=3)
    later = dataclasses.replace(base, tid=1, ts_ms=T1)
    store.insert_tracked_trades([later, base, peer])
    store.insert_tracked_trades([earlier_tid, base])
    assert store.tracked_trades("BTC", T0, T2) == (earlier_tid, peer, base, later)
    assert store.tracked_trades("ETH", T0, T2) == ()


def test_fills_cover_all_symbols_and_large_ids(store: ChainStore) -> None:
    big = 2**60 + 7
    liq = make_fill(
        1, big, "sell", 2.0, 2.0, symbol="ETH", fee_usd=None, crossed=False,
        liq_user=synthetic_address(1), liq_method="market", ts_ms=T1,
    )  # fmt: skip
    plain = make_fill(1, 5, "buy", 1.0, 0.0, ts_ms=T1)
    foreign = make_fill(2, 5, "sell", 1.0, 0.0, ts_ms=T1)  # 同一 tid 的对手方
    assert store.upsert_fills([liq, plain, foreign]) == 3
    assert store.fills(synthetic_address(1), T0, T2) == (plain, liq)
    assert store.fills(synthetic_address(2), T0, T2) == (foreign,)
    assert store.fills(synthetic_address(1), T0, T1) == ()


def test_profiles_filter_by_window(store: ChainStore) -> None:
    month = d.HlProfile(A, 30, T0, 12, 66.5, 2e5, 1e7, 0, 20.0, 40, "smart", "v1", T0)
    week = dataclasses.replace(
        month, window_days=7, rounds_n=0, win_rate_pct=None, maker_pct=None, tag=None
    )
    other = dataclasses.replace(month, address=B)
    store.upsert_profiles([other, month, week])
    store.upsert_profiles([dataclasses.replace(other, tag="weak")])
    assert store.profiles() == (week, month, dataclasses.replace(other, tag="weak"))
    assert store.profiles(7) == (week,)


def test_cohorts_reopen_overwrites_the_closed_row(store: ChainStore) -> None:
    closed = d.HlCohortRow(96_000.0, "long", B, T0, 5.0, closed_ms=T1)
    short = d.HlCohortRow(96_000.0, "short", A, T0, 2.0)
    higher = d.HlCohortRow(97_000.0, "long", A, T0, 1.0)
    store.upsert_cohorts([higher, short, closed])
    assert store.cohorts() == (closed, short, higher), "含已关闭的"
    reopened = d.HlCohortRow(96_000.0, "long", B, T2, 7.0)
    store.upsert_cohorts([reopened])
    assert store.cohorts() == (reopened, short, higher)


def test_liquidation_status_overwrites_in_place(store: ChainStore) -> None:
    suspect = d.HlLiqEventRow(T0, A, "BTC", "long", 5.0, 9e4, 4.5e5, "suspected")
    store.upsert_hl_liq_events([suspect])
    confirmed = dataclasses.replace(
        suspect, status="confirmed", method="market", closed_pnl_usd=-3e4,
        prev_account_value_usd=5e4,
    )  # fmt: skip
    store.upsert_hl_liq_events([confirmed])
    assert store.hl_liq_events("BTC", T0, T1) == (confirmed,)
    assert store.hl_liq_events("BTC", T0 - 1, T0) == ()


def test_position_of_another_account_is_rejected(repo: ChainRepo) -> None:
    mixed = dataclasses.replace(make_position_cur(1), position=make_position(2))
    with pytest.raises(ValueError, match="不是同一个"):
        repo.upsert_positions([mixed])
    assert repo.positions("BTC") == ()
