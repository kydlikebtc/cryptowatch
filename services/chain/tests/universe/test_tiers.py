"""分层、普查集合与用户级订阅名额。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from chain.domain import HlAddress, LeaderWindow
from chain.rules import HlUniverseRules
from chain.testing import (
    NOW_MS,
    default_rules,
    make_address_row,
    make_leader_row,
    synthetic_address,
)
from chain.universe import assign_tiers, select_census
from chain.universe.plan import select_stream_addresses

BASE: HlUniverseRules = default_rules().universe
RULES = BASE.model_copy(
    update={"tiers": BASE.tiers.model_copy(update={"hot_n": 10, "warm_n": 20})}
)  # fmt: skip


def _row(index: int, ntl: float | None, tier: Any = "cold", **fields: Any) -> HlAddress:
    return make_address_row(index, tier=tier, btc_ntl_usd=ntl, last_ok_ms=NOW_MS, **fields)


def _ranked(count: int, tier: Any = "cold") -> list[HlAddress]:
    """名义额递减的一串地址：编号 i 排第 i+1 名。"""
    return [_row(i, 1e9 - i * 1e6, tier) for i in range(count)]


def _tiers(rows: list[HlAddress]) -> dict[str, str]:
    changed = {row.address: row.tier for row in assign_tiers(rows, NOW_MS, RULES)}
    return {row.address: changed.get(row.address, row.tier) for row in rows}


def _tier_list(rows: list[HlAddress]) -> list[str]:
    tiers = _tiers(rows)
    return [tiers[row.address] for row in rows]


def test_ranks_fill_the_tiers_from_the_top() -> None:
    rows = [*_ranked(35), _row(100, 49_999), _row(101, 0), _row(102, 50_000)]
    assert _tier_list(rows) == [
        *["hot"] * 10, *["warm"] * 20, *["tail"] * 5, "cold", "cold", "tail",
    ]  # fmt: skip


def test_only_changed_rows_come_back_with_other_fields_untouched() -> None:
    rows = [_row(1, 1e6, "cold", tag="neutral", fail_count=2), _row(2, 9e5, "hot")]
    assert assign_tiers(rows, NOW_MS, RULES) == (replace(rows[0], tier="hot"),)


def test_demotion_needs_ten_percent_over_capacity_promotion_does_not() -> None:
    rows = _ranked(40)
    current = {9: "warm", 10: "hot", 11: "hot", 30: "warm", 32: "warm", 33: "warm", 34: "tail"}
    rows = [replace(row, tier=current.get(i, "tail")) for i, row in enumerate(rows)]  # type: ignore[arg-type]
    tiers = _tier_list(rows)
    assert tiers[9] == "hot"  # 第 10 名：升层立即生效
    assert tiers[10] == "hot"  # 第 11 名：没超过 11，留在热层
    assert tiers[11] == "warm"  # 第 12 名：超过 110%，降层
    assert tiers[32] == "warm"  # 第 33 名：正好 110%
    assert tiers[33] == "tail"
    assert tiers[34] == "tail"


def test_hot_row_far_down_keeps_the_warm_margin() -> None:
    rows = [replace(row, tier="tail") for row in _ranked(40)]
    rows[31] = replace(rows[31], tier="hot")
    assert _tier_list(rows)[31] == "warm"


@pytest.mark.parametrize(
    ("size", "fields"),
    [
        (0, {"pinned": True}), (0, {"is_whale": True}),
        (900, {"tag": "smart"}), (900, {"tag": "weak"}),
    ],
)  # fmt: skip
def test_forced_hot_ignores_rank(size: float, fields: dict[str, Any]) -> None:
    rows = [*_ranked(35), _row(100, size, **fields)]
    assert _tier_list(rows)[-1] == "hot"


@pytest.mark.parametrize("tier", ["hot", "warm", "tail", "cold"])
@pytest.mark.parametrize("tag", ["smart", "weak"])
def test_flat_tagged_addresses_stay_tracked_without_a_hot_place(tag: str, tier: str) -> None:
    """没有仓位的不占热层：几百个空仓的会把最大的一批挤过期。留在尾层，开仓由成交流触发刷新。"""
    assert _tier_list([_row(100, 0, tier, tag=tag)]) == ["tail"]


@pytest.mark.parametrize("tag", ["mm", "neutral"])
def test_other_tags_do_not_force_hot(tag: str) -> None:
    assert _tier_list([_row(100, 0, "hot", tag=tag)]) == ["cold"]


def test_never_polled_addresses_keep_their_tier() -> None:
    rows = [make_address_row(1, tier="hot"), make_address_row(2, tier="cold", btc_ntl_usd=1e9)]
    assert assign_tiers(rows, NOW_MS, RULES) == ()


def test_equal_notional_is_broken_by_address() -> None:
    rows = [_row(i, 1e6) for i in range(12)]
    hot = {address for address, tier in _tiers(rows).items() if tier == "hot"}
    assert hot == set(sorted(row.address for row in rows)[:10])


def test_census_keeps_recent_traders_and_rich_old_ones() -> None:
    old_volume = LeaderWindow(0, 0, 5e6)
    rich_idle = replace(make_leader_row(1, account_value_usd=1e5, month_vlm=0), all_time=old_volume)
    poor_idle = replace(make_leader_row(2, account_value_usd=9e4, month_vlm=0), all_time=old_volume)
    rich_never = make_leader_row(3, account_value_usd=1e7, month_vlm=0)
    small = make_leader_row(4, account_value_usd=10, month_vlm=1, month_pnl=-3)
    big = make_leader_row(5, month_vlm=2e7, month_pnl=40_000)
    census = select_census([rich_idle, poor_idle, rich_never, small, big, big], NOW_MS, BASE)
    assert [row.address for row in census] == [synthetic_address(i) for i in (5, 4, 1)]
    top = census[0]
    assert (top.source, top.tier, top.first_seen_ms) == ("leaderboard", "cold", NOW_MS)
    assert (top.month_pnl_usd, top.month_vlm_usd) == (40_000, 2e7)
    assert top.month_roi_pct == pytest.approx(8)
    assert top.last_ok_ms is None


def test_census_ties_are_broken_by_address() -> None:
    rows = [make_leader_row(i) for i in range(6)]
    census = select_census(rows, NOW_MS, BASE)
    assert [row.address for row in census] == sorted(row.address for row in rows)


def test_stream_places_go_to_pinned_then_largest_tagged() -> None:
    rows = [
        _row(1, 5e6, tag="smart"), _row(2, 9e6, tag="weak"), _row(3, 9e9),
        _row(4, None, pinned=True), _row(5, 1e6, pinned=True), _row(6, 8e6, tag="mm"),
    ]  # fmt: skip
    expected = tuple(synthetic_address(i) for i in (5, 4, 2, 1))
    assert select_stream_addresses(rows, 10) == expected
    assert select_stream_addresses(rows, 3) == expected[:3]
    assert select_stream_addresses(rows, 0) == ()
