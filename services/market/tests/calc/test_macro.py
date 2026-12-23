"""宏观：稳定币总市值条目与未接入条目的组装。"""

from __future__ import annotations

import pytest

from market.calc.macro import build_macro_block
from market.calc.types import MacroInputs
from market.domain import StablecoinCap
from market.rules import MarketRules

DAY_MS = 86_400_000
TODAY = 1_800_000_000_000 // DAY_MS * DAY_MS


def _caps(days: int, latest: float = 315e9, week_ago: float = 300e9) -> list[StablecoinCap]:
    """最近 `days` 个日度点（升序），最新一点为 `latest`，7 天前那点为 `week_ago`。"""
    caps = []
    for ago in range(days - 1, -1, -1):
        total = latest if ago == 0 else week_ago if ago == 7 else 1e9
        caps.append(StablecoinCap(TODAY - ago * DAY_MS, total))
    return caps


def test_stablecoin_item_matches_hand_calculation(rules: MarketRules) -> None:
    block = build_macro_block(MacroInputs(_caps(30), None), rules.macro)
    first = block.items[0]
    assert (first.id, first.title, first.available, first.reason) == (
        "stablecoin_cap", "稳定币总市值", True, None,
    )  # fmt: skip
    assert first.value == pytest.approx(315.0)
    assert first.unit == "usd_bn"
    assert first.change_7d_pct == pytest.approx(5.0)
    assert first.as_of_ms == TODAY
    assert first.source == "DefiLlama"


def test_unavailable_items_follow_in_rule_order(rules: MarketRules) -> None:
    block = build_macro_block(MacroInputs(_caps(30), None), rules.macro)
    rest = block.items[1:]
    assert [i.id for i in rest] == [u.id for u in rules.macro.unavailable]
    assert [i.id for i in rest] == [
        "etf_flow", "onchain_pnl", "onchain_cdd", "econ_calendar", "kalshi_fed", "nasdaq",
    ]  # fmt: skip
    for item, rule in zip(rest, rules.macro.unavailable, strict=True):
        assert (item.title, item.available, item.reason) == (rule.title, False, rule.reason)
        assert (item.value, item.unit, item.change_7d_pct, item.as_of_ms, item.source) == (
            None, None, None, None, None,
        )  # fmt: skip


@pytest.mark.parametrize(
    ("error", "reason"), [("DefiLlama 请求超时", "DefiLlama 请求超时"), (None, "暂无数据")]
)
def test_stablecoin_item_without_data(rules: MarketRules, error: str | None, reason: str) -> None:
    first = build_macro_block(MacroInputs([], error), rules.macro).items[0]
    assert (first.id, first.available, first.reason) == ("stablecoin_cap", False, reason)
    assert (first.value, first.change_7d_pct, first.as_of_ms) == (None, None, None)


@pytest.mark.parametrize(("days", "has_change"), [(1, False), (7, False), (8, True), (40, True)])
def test_change_needs_enough_history(rules: MarketRules, days: int, has_change: bool) -> None:
    first = build_macro_block(MacroInputs(_caps(days), None), rules.macro).items[0]
    assert first.value == pytest.approx(315.0)
    assert (first.change_7d_pct is not None) is has_change


def test_change_is_null_when_the_reference_day_is_missing(rules: MarketRules) -> None:
    caps = [c for c in _caps(30) if c.ts_ms != TODAY - 7 * DAY_MS]
    first = build_macro_block(MacroInputs(caps, None), rules.macro).items[0]
    assert first.available is True
    assert first.change_7d_pct is None  # 不拿 6 天前或 8 天前的点冒充


def test_change_is_null_when_the_reference_value_is_zero(rules: MarketRules) -> None:
    first = build_macro_block(MacroInputs(_caps(30, week_ago=0.0), None), rules.macro).items[0]
    assert first.change_7d_pct is None


def test_change_days_follow_the_rules(rules: MarketRules) -> None:
    three = rules.macro.model_copy(update={"change_days": 3})
    caps = [StablecoinCap(TODAY - 3 * DAY_MS, 200e9), StablecoinCap(TODAY, 150e9)]
    first = build_macro_block(MacroInputs(caps, None), three).items[0]
    assert first.change_7d_pct == pytest.approx(-25.0)


def test_latest_point_wins_even_if_error_is_set(rules: MarketRules) -> None:
    # 本轮拉取失败但库里还有旧数据：照常展示，as_of_ms 反映数据时刻。
    first = build_macro_block(MacroInputs(_caps(30), "本轮请求失败"), rules.macro).items[0]
    assert first.available is True
    assert first.reason is None
