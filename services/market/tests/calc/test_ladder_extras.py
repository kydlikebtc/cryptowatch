"""build_ladder_block 的 P2 入口：不给 extras 等于 1.0 的行为；给了就接上 P2 的类别与条目。"""

from __future__ import annotations

import pytest

from contract import DEFAULT_VIEW_PCT, LadderCategory, LadderItem
from contract.samples import build_ladder_block as build_sample_ladder
from market.calc import ladder
from market.calc.ladder import build_ladder_block
from market.calc.ladder_p2 import P2Items
from market.calc.types_p2 import LadderExtras
from market.rules import load_rules
from market.rules.p2 import load_structure_rules

PRICE = 97_000.0
STRUCTURE_RULES = load_structure_rules()
P2_RULES = STRUCTURE_RULES.ladder
MARKET_VERSION = load_rules().rule_version


def _extras() -> LadderExtras:
    return LadderExtras(
        1_797_674_400_000,
        None,
        None,
        (),
        (),
        (),
        P2_RULES,
        STRUCTURE_RULES.breakout,
        STRUCTURE_RULES.rule_version,
    )


def test_without_extras_block_is_plain_and_uses_default_view() -> None:
    block = build_ladder_block(PRICE, None, None, None, load_rules().ladder, MARKET_VERSION)
    assert block.past == ()
    assert block.view_pct == DEFAULT_VIEW_PCT
    assert {c.id for c in block.categories} == set(load_rules().ladder.categories)


def test_extras_append_p2_categories_items_and_view(monkeypatch: pytest.MonkeyPatch) -> None:
    sample = build_sample_ladder()
    p2_ids = set(P2_RULES.categories)
    fake = P2Items(
        categories=tuple(c for c in sample.categories if c.id in p2_ids),
        upcoming=tuple(i for i in sample.upcoming if i.cat in p2_ids),
        past=sample.past,
    )
    seen: list[tuple[float | None, LadderExtras]] = []

    def fake_p2(price: float | None, extras: LadderExtras) -> P2Items:
        seen.append((price, extras))
        return fake

    monkeypatch.setattr(ladder, "p2_items", fake_p2)
    extras = _extras()
    block = build_ladder_block(PRICE, None, None, None, load_rules().ladder, MARKET_VERSION, extras)
    assert seen == [(PRICE, extras)]
    assert block.view_pct == P2_RULES.view_pct
    assert block.past == sample.past
    assert block.categories[-len(fake.categories) :] == fake.categories
    assert all(isinstance(c, LadderCategory) for c in block.categories)
    prices = [i.price for i in block.upcoming]
    assert prices == sorted(prices, reverse=True)
    assert {i.cat for i in block.upcoming} == {"range"}
    assert all(isinstance(i, LadderItem) for i in block.past)


@pytest.mark.parametrize("column", ["upcoming", "past", None])
def test_rule_version_names_both_rule_files_only_with_structure_items(
    monkeypatch: pytest.MonkeyPatch, column: str | None
) -> None:
    """P5 规格 1.2：有结构条目写 `{行情规则}+{结构规则}`，没有时只写前者。"""
    sample = build_sample_ladder()
    items = {
        "upcoming": tuple(i for i in sample.upcoming if i.cat in P2_RULES.categories),
        "past": sample.past,
    }
    categories = tuple(c for c in sample.categories if c.id in P2_RULES.categories)
    fake = P2Items(categories, **({} if column is None else {column: items[column]}))
    monkeypatch.setattr(ladder, "p2_items", lambda price, extras: fake)
    block = build_ladder_block(
        PRICE, None, None, None, load_rules().ladder, MARKET_VERSION, _extras()
    )
    both = f"{MARKET_VERSION}+{STRUCTURE_RULES.rule_version}"
    assert block.rule_version == (MARKET_VERSION if column is None else both)
    assert both == "market-rules-v2+structure-rules-v1"

    plain = build_ladder_block(PRICE, None, None, None, load_rules().ladder, MARKET_VERSION)
    assert plain.rule_version == MARKET_VERSION


def test_p2_items_default_is_empty() -> None:
    assert P2Items() == P2Items((), (), ())
