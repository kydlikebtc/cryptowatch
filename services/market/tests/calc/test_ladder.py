"""ladder.build_ladder_block：条目汇集、side 判定、优先级与排序（规格 3.5）。"""

from __future__ import annotations

import pytest

from contract import (
    DerivativesBlock,
    LadderItem,
    NakedPoc,
    OptionLevel,
    OptionsBlock,
    StructureBlock,
    VpLevels,
    VpPair,
    VpSet,
    Wall,
    WallSide,
)
from contract.samples import (
    build_derivatives_block,
    build_options_block,
    build_structure_block,
)
from contract.samples import build_ladder_block as build_sample_ladder
from contract.samples import terminal_data as td
from market.calc.ladder import build_ladder_block
from market.rules import load_rules
from market.rules.model import LadderRules

PRICE = 100_000.0
VERSION = "market-rules-test"


@pytest.fixture(scope="module")
def rules() -> LadderRules:
    return load_rules().ladder


def _levels(val: float, poc: float, vah: float, bin_usd: float = 10.0) -> VpLevels:
    return VpLevels(val=val, poc=poc, vah=vah, bin_usd=bin_usd, volume_btc=1234.5, va_rel="inside")


def _structure(
    *,
    month: VpPair | None = None,
    week: VpPair | None = None,
    day: VpPair | None = None,
    naked: tuple[NakedPoc, ...] = (),
) -> StructureBlock:
    empty = VpPair(cur=None, prev=None)
    return StructureBlock(
        vp=VpSet(month=month or empty, week=week or empty, day=day or empty),
        naked_pocs=naked,
        venues_used=("binance", "bybit"),
    )


def _by_label(items: tuple[LadderItem, ...]) -> dict[str, LadderItem]:
    return {item.label: item for item in items}


def test_matches_contract_sample_ladder(rules: LadderRules) -> None:
    # 契约样例的梯度图就是按同一套规则由三个样例块汇成的：逐条核对价位、类别、标签、优先级等。
    structure, options, derivatives = (
        build_structure_block(),
        build_options_block(),
        build_derivatives_block(),
    )
    block = build_ladder_block(td.PRICE, structure, options, derivatives, rules, VERSION)
    sample = build_sample_ladder()

    def key(item: LadderItem) -> tuple[object, ...]:
        return (
            item.price,
            item.cat,
            item.label,
            item.priority,
            item.strength,
            item.side,
            item.amount_m,
        )

    # 样例的挂单墙只列了币安、标签不带场所名（场所名与另一家由下面的测试单独核对）
    def without_venue(item: LadderItem) -> LadderItem:
        return item.model_copy(update={"label": item.label.removeprefix("币安")})

    upcoming = [without_venue(i) for i in block.upcoming if ("场所", "Coinbase 现货") not in i.kv]
    # 样例是 1.1 的完整梯度图；不给 extras 时只出 1.0 的四类，所以先把 P2 的类别滤掉再比
    p1_cats = set(rules.categories)
    p1_sample = [i for i in sample.upcoming if i.cat in p1_cats]
    assert [key(i) for i in upcoming] == [key(i) for i in p1_sample]
    assert block.categories == tuple(c for c in sample.categories if c.id in p1_cats)
    assert block.price == sample.price
    assert block.bucket_usd == sample.bucket_usd
    assert block.past == ()
    # 没有 P2 的结构条目：只写行情规则的版本
    assert block.rule_version == VERSION


def test_side_is_resistance_above_support_below_neutral_at_price(rules: LadderRules) -> None:
    day = VpPair(cur=_levels(99_000.0, PRICE, 101_000.0), prev=None)
    block = build_ladder_block(PRICE, _structure(day=day), None, None, rules, VERSION)
    sides = {item.label: item.side for item in block.upcoming}
    assert sides == {"日 VAH": "resistance", "日 POC": "neutral", "日 VAL": "support"}


def test_side_is_neutral_without_price(rules: LadderRules) -> None:
    day = VpPair(cur=_levels(99_000.0, 100_000.0, 101_000.0), prev=None)
    block = build_ladder_block(None, _structure(day=day), None, None, rules, VERSION)
    assert block.price is None
    assert {item.side for item in block.upcoming} == {"neutral"}


def test_structure_priority_month_over_week_over_day_and_poc_over_edges(
    rules: LadderRules,
) -> None:
    structure = _structure(
        month=VpPair(cur=_levels(90_000.0, 95_000.0, 99_000.0, 50.0), prev=None),
        week=VpPair(cur=_levels(91_000.0, 96_000.0, 98_000.0, 25.0), prev=None),
        day=VpPair(
            cur=_levels(92_000.0, 97_000.0, 97_500.0),
            prev=_levels(93_000.0, 94_000.0, 94_500.0),
        ),
    )
    items = _by_label(build_ladder_block(PRICE, structure, None, None, rules, VERSION).upcoming)
    assert items["月 POC"].priority == rules.period_base["month"] + rules.poc_bonus
    assert items["月 VAH"].priority == items["月 VAL"].priority == rules.period_base["month"]
    assert items["周 POC"].priority == rules.period_base["week"] + rules.poc_bonus
    assert items["日 VAL"].priority == rules.period_base["day"]
    assert items["上日 POC"].priority == (
        rules.period_base["day"] + rules.poc_bonus - rules.prev_penalty
    )
    assert items["上日 VAH"].priority == rules.period_base["day"] - rules.prev_penalty
    assert items["月 POC"].priority > items["周 POC"].priority > items["日 POC"].priority
    assert items["月 VAL"].priority > items["周 VAL"].priority > items["日 VAL"].priority
    assert items["日 POC"].priority > items["日 VAH"].priority
    assert all(item.cat == "structure" and item.amount_m is None for item in items.values())
    assert items["月 POC"].strength == "high"
    assert items["上日 VAH"].strength == "med"
    assert ("档宽", "$50") in items["月 POC"].kv


def test_naked_poc_items(rules: LadderRules) -> None:
    naked = (
        NakedPoc(period="month", period_start_ms=0, price=88_000.0, age_periods=2),
        NakedPoc(period="day", period_start_ms=0, price=104_000.0, age_periods=5),
    )
    block = build_ladder_block(PRICE, _structure(naked=naked), None, None, rules, VERSION)
    assert [(i.price, i.cat, i.label, i.priority, i.side) for i in block.upcoming] == [
        (104_000.0, "naked_poc", "裸 POC（日）", rules.naked_base["day"], "resistance"),
        (88_000.0, "naked_poc", "裸 POC（月）", rules.naked_base["month"], "support"),
    ]
    assert ("距今", "5 个日") in block.upcoming[0].kv


def _options_with(levels: tuple[OptionLevel, ...]) -> OptionsBlock:
    sample = build_options_block()
    return sample.model_copy(update={"levels": levels})


def test_option_priority_grows_with_expiry_oi_share(rules: LadderRules) -> None:
    sample = build_options_block()
    near, far = sample.expiries[0], max(sample.expiries, key=lambda e: e.oi_share)
    assert far.oi_share > near.oi_share
    levels = (
        OptionLevel(kind="call_wall", price=105_000.0, label="看涨墙 A", expiry=near.expiry),
        OptionLevel(kind="call_wall", price=110_000.0, label="看涨墙 B", expiry=far.expiry),
        OptionLevel(kind="gamma_flip", price=95_000.0, label="Gamma 翻转", expiry=None),
        OptionLevel(kind="max_pain", price=96_000.0, label="痛点 X", expiry="2030-01-01"),
    )
    items = _by_label(
        build_ladder_block(PRICE, None, _options_with(levels), None, rules, VERSION).upcoming
    )
    assert items["看涨墙 A"].priority == rules.option_base + round(
        rules.option_share_weight * near.oi_share
    )
    assert items["看涨墙 B"].priority > items["看涨墙 A"].priority
    assert items["Gamma 翻转"].priority == rules.chain_level
    # 交割日不在 expiries 里（不该发生）：按占比 0 处理，不报错。
    assert items["痛点 X"].priority == rules.option_base
    assert all(item.cat == "options" for item in items.values())
    assert ("交割日", near.expiry) in items["看涨墙 A"].kv


def test_priority_is_clamped_to_0_100(rules: LadderRules) -> None:
    heavy = rules.model_copy(update={"option_share_weight": 10_000.0, "prev_penalty": 100})
    sample = build_options_block()
    levels = (
        OptionLevel(
            kind="put_wall", price=90_000.0, label="看跌墙", expiry=sample.expiries[0].expiry
        ),
    )
    day = VpPair(cur=None, prev=_levels(99_000.0, 100_500.0, 101_000.0))
    block = build_ladder_block(
        PRICE, _structure(day=day), _options_with(levels), None, heavy, VERSION
    )
    items = _by_label(block.upcoming)
    assert items["看跌墙"].priority == 100
    assert items["看跌墙"].strength == "high"
    assert items["上日 VAL"].priority == 0


def _wall(side: WallSide, price: float, btc: float = 40.0) -> Wall:
    return Wall(side=side, price=price, btc=btc, usd_m=btc / 10, persistence="new")


def _with_walls(binance: tuple[Wall, ...], coinbase: tuple[Wall, ...]) -> DerivativesBlock:
    """两家现货的挂单墙各为给定的几条，其余照样例。"""
    sample = build_derivatives_block()
    walls = {"binance": binance, "coinbase": coinbase}
    spot = tuple(row.model_copy(update={"walls": walls[row.venue]}) for row in sample.spot)
    assert [row.venue for row in spot] == ["binance", "coinbase"]
    return sample.model_copy(update={"spot": spot})


def test_orderbook_walls_carry_their_own_numbers(rules: LadderRules) -> None:
    derivatives: DerivativesBlock = build_derivatives_block()
    walls = [(row.venue, wall) for row in derivatives.spot for wall in row.walls]
    assert walls, "样例里现货应有挂单墙"
    block = build_ladder_block(td.PRICE, None, None, derivatives, rules, VERSION)
    assert len(block.upcoming) == len(walls)
    assert {i.cat for i in block.upcoming} == {"orderbook"}
    names = {"binance": "币安", "coinbase": "Coinbase "}
    got = {(i.label, i.price): i for i in block.upcoming}
    for venue, wall in walls:
        item = got[f"{names[venue]}现货{'卖墙' if wall.side == 'ask' else '买墙'}", wall.price]
        assert item.priority == rules.wall[wall.persistence]
        assert item.amount_m == wall.usd_m


def test_walls_of_both_venues_are_listed_and_named(rules: LadderRules) -> None:
    derivatives = _with_walls(
        (_wall("ask", 101_000.0), _wall("bid", 99_000.0)),
        (_wall("ask", 102_000.0), _wall("bid", 98_000.0)),
    )
    block = build_ladder_block(PRICE, None, None, derivatives, rules, VERSION)
    assert [(i.price, i.label, dict(i.kv)["场所"], i.side) for i in block.upcoming] == [
        (102_000.0, "Coinbase 现货卖墙", "Coinbase 现货", "resistance"),
        (101_000.0, "币安现货卖墙", "币安现货", "resistance"),
        (99_000.0, "币安现货买墙", "币安现货", "support"),
        (98_000.0, "Coinbase 现货买墙", "Coinbase 现货", "support"),
    ]


def test_walls_at_the_same_price_are_kept_apart(rules: LadderRules) -> None:
    """同一价位两家都有墙：各留各的一条，不合并金额，顺序固定。"""
    derivatives = _with_walls((_wall("ask", 101_000.0, 40.0),), (_wall("ask", 101_000.0, 70.0),))
    block = build_ladder_block(PRICE, None, None, derivatives, rules, VERSION)
    assert [(i.label, i.amount_m) for i in block.upcoming] == [
        ("Coinbase 现货卖墙", 7.0), ("币安现货卖墙", 4.0),
    ]  # fmt: skip


@pytest.mark.parametrize("missing", ["binance", "coinbase"])
def test_one_venue_without_walls_does_not_hide_the_other(rules: LadderRules, missing: str) -> None:
    wall = (_wall("bid", 99_000.0),)
    derivatives = _with_walls(*((), wall) if missing == "binance" else (wall, ()))
    (item,) = build_ladder_block(PRICE, None, None, derivatives, rules, VERSION).upcoming
    assert item.label == ("Coinbase 现货买墙" if missing == "binance" else "币安现货买墙")


def test_missing_blocks_give_empty_ladder_with_all_categories(rules: LadderRules) -> None:
    block = build_ladder_block(PRICE, None, None, None, rules, VERSION)
    assert block.upcoming == ()
    assert block.past == ()
    assert [(c.id, c.name, c.side) for c in block.categories] == [
        (cat_id, name, "upcoming") for cat_id, name in rules.categories.items()
    ]
    assert block.bucket_usd == rules.bucket_usd


def test_sorted_by_price_desc_then_priority_desc(rules: LadderRules) -> None:
    structure = _structure(
        month=VpPair(cur=_levels(90_000.0, 95_000.0, 99_000.0, 50.0), prev=None),
        day=VpPair(cur=_levels(95_000.0, 97_000.0, 99_000.0), prev=None),
        naked=(NakedPoc(period="week", period_start_ms=0, price=99_000.0, age_periods=1),),
    )
    block = build_ladder_block(PRICE, structure, None, None, rules, VERSION)
    keys = [(-i.price, -i.priority) for i in block.upcoming]
    assert keys == sorted(keys)
    at_99k = [i.label for i in block.upcoming if i.price == 99_000.0]
    assert at_99k == ["月 VAH", "裸 POC（周）", "日 VAH"]


def test_strength_threshold_comes_from_rules(rules: LadderRules) -> None:
    day = VpPair(cur=_levels(99_000.0, 100_000.0, 101_000.0), prev=None)
    low = rules.model_copy(update={"strength_high_min": 0})
    high = rules.model_copy(update={"strength_high_min": 100})
    assert {
        i.strength
        for i in build_ladder_block(PRICE, _structure(day=day), None, None, low, VERSION).upcoming
    } == {"high"}
    assert {
        i.strength
        for i in build_ladder_block(PRICE, _structure(day=day), None, None, high, VERSION).upcoming
    } == {"med"}


def test_wall_side_follows_the_book_side_not_the_price_comparison(rules: LadderRules) -> None:
    """M-6 / U-7：墙来自现货订单簿、梯度图现价是永续实时价——卖墙一律是阻力、买墙一律是支撑。"""
    sample = build_derivatives_block()
    ask = Wall(side="ask", price=100_000.0, btc=40.0, usd_m=4.0, persistence="new")
    bid = Wall(side="bid", price=100_050.0, btc=30.0, usd_m=3.0, persistence="stable")
    spot = (sample.spot[0].model_copy(update={"walls": (ask, bid)}), *sample.spot[1:])
    derivatives = sample.model_copy(update={"spot": spot})
    # 永续现价 100020：卖墙标价在其下方、买墙标价在其上方（现货与永续的价差）
    block = build_ladder_block(100_020.0, None, None, derivatives, rules, VERSION)
    sides = {item.label: item.side for item in block.upcoming}
    assert sides["币安现货卖墙"] == "resistance"
    assert sides["币安现货买墙"] == "support"
