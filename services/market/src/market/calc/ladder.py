"""价格梯度图计算器（规格 3.5）：把结构、裸 POC、期权位、现货挂单墙汇成条目并定优先级。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from common.logging import get_logger
from contract import (
    DEFAULT_VIEW_PCT,
    DerivativesBlock,
    LadderBlock,
    LadderCategory,
    LadderItem,
    LadderSide,
    NakedPoc,
    OptionLevel,
    OptionsBlock,
    SpotVenue,
    StructureBlock,
    VpLevels,
    VpPeriod,
    Wall,
)
from market.calc.ladder_p2 import P2Items, p2_items
from market.calc.types_p2 import LadderExtras
from market.rules.model import LadderRules
from market.sentinel.texts import VENUE_LABELS

__all__ = ["build_ladder_block"]

_log = get_logger(__name__)

_PERIODS: Final[tuple[VpPeriod, ...]] = ("month", "week", "day")
_PERIOD_CN: Final[Mapping[VpPeriod, str]] = {"month": "月", "week": "周", "day": "日"}
_MIN_PRIORITY: Final = 0
_MAX_PRIORITY: Final = 100
_PCT: Final = 100.0
_CAT_STRUCTURE: Final = "structure"
_CAT_NAKED: Final = "naked_poc"
_CAT_OPTIONS: Final = "options"
_CAT_ORDERBOOK: Final = "orderbook"

Kv = tuple[tuple[str, str], ...]


def _side(level: float, price: float | None) -> LadderSide:
    if price is None or level == price:
        return "neutral"
    return "resistance" if level > price else "support"


class _ItemFactory:
    """带着现价与规则造条目：统一处理优先级截断、强度与 side。"""

    def __init__(self, price: float | None, rules: LadderRules) -> None:
        self._price = price
        self._rules = rules

    def make(
        self,
        level: float,
        cat: str,
        label: str,
        detail: str,
        priority: int,
        kv: Kv,
        amount_m: float | None = None,
        side: LadderSide | None = None,
    ) -> LadderItem:
        """`side` 给了就直接用（条目自带方向，如挂单墙）；否则按价位与现价的大小判定。"""
        clamped = max(_MIN_PRIORITY, min(_MAX_PRIORITY, priority))
        return LadderItem(
            price=level,
            cat=cat,
            label=label,
            detail=detail,
            strength="high" if clamped >= self._rules.strength_high_min else "med",
            priority=clamped,
            side=side if side is not None else _side(level, self._price),
            amount_m=amount_m,
            kv=kv,
        )


def _vp_items(
    factory: _ItemFactory,
    period: VpPeriod,
    levels: VpLevels | None,
    venues: str,
    rules: LadderRules,
    *,
    prev: bool,
) -> tuple[LadderItem, ...]:
    if levels is None:
        return ()
    cn = _PERIOD_CN[period]
    prefix = f"上{cn}" if prev else cn
    base = rules.period_base[period] - (rules.prev_penalty if prev else 0)
    kv: Kv = (
        ("周期", "上一个完整周期" if prev else "当前"),
        ("档宽", f"${levels.bin_usd:g}"),
        ("成交量", f"{levels.volume_btc:,.0f} 币"),
        ("口径", f"合成成交量（{venues}）"),
    )
    lines = (("VAH", levels.vah, 0), ("POC", levels.poc, rules.poc_bonus), ("VAL", levels.val, 0))
    return tuple(
        factory.make(level, _CAT_STRUCTURE, f"{prefix} {name}", "成交量分布", base + bonus, kv)
        for name, level, bonus in lines
    )


def _structure_items(
    factory: _ItemFactory, block: StructureBlock, rules: LadderRules
) -> tuple[LadderItem, ...]:
    venues = "+".join(block.venues_used) or "无"
    items: tuple[LadderItem, ...] = ()
    for period in _PERIODS:
        pair = getattr(block.vp, period)
        items += _vp_items(factory, period, pair.cur, venues, rules, prev=False)
        items += _vp_items(factory, period, pair.prev, venues, rules, prev=True)
    return items + tuple(_naked_item(factory, poc, rules) for poc in block.naked_pocs)


def _naked_item(factory: _ItemFactory, poc: NakedPoc, rules: LadderRules) -> LadderItem:
    cn = _PERIOD_CN[poc.period]
    kv: Kv = (("周期", f"{cn}线"), ("距今", f"{poc.age_periods} 个{cn}"), ("状态", "此后未被触及"))
    return factory.make(
        poc.price, _CAT_NAKED, f"裸 POC（{cn}）", "未回测", rules.naked_base[poc.period], kv
    )


def _option_item(
    factory: _ItemFactory, level: OptionLevel, shares: Mapping[str, float], rules: LadderRules
) -> LadderItem:
    if level.expiry is None:
        kv: Kv = (("口径", "全链"), ("来源", "Deribit"))
        return factory.make(
            level.price, _CAT_OPTIONS, level.label, "全链 Gamma", rules.chain_level, kv
        )
    share = shares.get(level.expiry, 0.0)
    kv = (("交割日", level.expiry), ("OI 占比", f"{share * _PCT:.1f}%"), ("来源", "Deribit"))
    priority = rules.option_base + round(rules.option_share_weight * share)
    return factory.make(level.price, _CAT_OPTIONS, level.label, "期权位", priority, kv)


def _spot_name(venue: SpotVenue) -> str:
    """现货场所的中文写法；英文名后面补一个空格。例：币安现货、Coinbase 现货。"""
    name = VENUE_LABELS[venue]
    return f"{name} 现货" if name.isascii() else f"{name}现货"


def _wall_item(
    factory: _ItemFactory, venue: SpotVenue, wall: Wall, rules: LadderRules
) -> LadderItem:
    spot = _spot_name(venue)
    kv: Kv = (
        ("挂单量", f"{wall.btc:,.1f} 币"),
        ("持续性", "稳" if wall.persistence == "stable" else "新"),
        ("场所", spot),
    )
    return factory.make(
        wall.price,
        _CAT_ORDERBOOK,
        f"{spot}{'卖墙' if wall.side == 'ask' else '买墙'}",
        "现货挂单墙",
        rules.wall[wall.persistence],
        kv,
        amount_m=wall.usd_m,
        # 墙来自现货订单簿，梯度图的现价是永续实时价：两者有价差，方向以订单簿的买卖侧为准
        side="resistance" if wall.side == "ask" else "support",
    )


def _all_items(
    factory: _ItemFactory,
    structure: StructureBlock | None,
    options: OptionsBlock | None,
    derivatives: DerivativesBlock | None,
    rules: LadderRules,
) -> tuple[LadderItem, ...]:
    items: tuple[LadderItem, ...] = ()
    if structure is not None:
        items += _structure_items(factory, structure, rules)
    if options is not None:
        shares = {row.expiry: row.oi_share for row in options.expiries}
        items += tuple(_option_item(factory, lv, shares, rules) for lv in options.levels)
    if derivatives is not None:
        items += tuple(
            _wall_item(factory, row.venue, wall, rules)
            for row in derivatives.spot
            for wall in row.walls
        )
    return items


def _rule_version(market: str, extras: LadderExtras | None, p2: P2Items) -> str:
    """产出这些条目的规则版本：有结构条目时两份规则都写上，没有时只写行情规则。"""
    if extras is None or not (p2.upcoming or p2.past):
        return market
    return f"{market}+{extras.rule_version}"


def build_ladder_block(
    price: float | None,
    structure: StructureBlock | None,
    options: OptionsBlock | None,
    derivatives: DerivativesBlock | None,
    rules: LadderRules,
    rule_version: str,
    extras: LadderExtras | None = None,
) -> LadderBlock:
    """由另外三个块（加上 P2 的结构输入）组装 ladder 块（任一为 None 就少那一类条目，不报错）。

    - `categories`：`rules.categories` 全部列出，`side` 都是 "upcoming"；给了 `extras` 时再接上
      P2 的类别（`ladder_p2.p2_items`），`view_pct` 取 `extras.rules.view_pct`，否则取契约默认值。
    - `past`：没有 `extras` 时为空；有则是 P2 的已发生条目，按契约排成价格降序、同价按 `time_ms`
      降序（前端按桶分组后再按时间排）。
    - `structure`：月 / 周 / 日 × cur / prev × VAH / POC / VAL。优先级 =
      `period_base[period]` + POC 加 `poc_bonus` − prev 减 `prev_penalty`。
    - `naked_poc`：每个裸 POC 一条，优先级 `naked_base[period]`。
    - `options`：`options.levels` 每个一条；带交割日的优先级 =
      `option_base + round(option_share_weight × 该交割日 oi_share)`，全链口径的用 `chain_level`。
    - `orderbook`：`derivatives.spot` 里每个现货场所的挂单墙，标签写明是哪一家，优先级
      `wall[persistence]`，`amount_m = usd_m`；其余类别 `amount_m` 为 null。同一价位两家都有墙时
      各留一条：两家的订单簿互不相通，合并金额会造出一堵并不存在的墙。
    - 优先级截断到 [0, 100]；`strength`：≥ `strength_high_min` 为 high，否则 med。
    - `side`：价位高于 `price` 为 resistance，低于为 support，相等或 `price` 为 None 时 neutral；
      挂单墙例外——卖墙恒为 resistance、买墙恒为 support（不按价位比较）。
    - `upcoming` 按价格降序、同价按优先级降序；`bucket_usd` 取规则值。
    - `rule_version`：入参（`rules` 所在文件的版本），有 P2 的结构条目时写成
      `{rule_version}+{extras.rule_version}`。
    """
    items = _all_items(_ItemFactory(price, rules), structure, options, derivatives, rules)
    p2 = P2Items() if extras is None else p2_items(price, extras)
    items += p2.upcoming
    counts: dict[str, int] = {}
    for item in items:
        counts[item.cat] = counts.get(item.cat, 0) + 1
    _log.info(
        "ladder_built",
        price=price,
        items=len(items),
        past=len(p2.past),
        p2=extras is not None,
        by_category=counts,
        missing_blocks=[
            name
            for name, block in (
                ("structure", structure),
                ("options", options),
                ("derivatives", derivatives),
            )
            if block is None
        ],
    )
    return LadderBlock(
        price=price,
        bucket_usd=rules.bucket_usd,
        categories=tuple(
            LadderCategory(id=cat_id, name=name, side="upcoming")
            for cat_id, name in rules.categories.items()
        )
        + p2.categories,
        upcoming=tuple(sorted(items, key=lambda i: (-i.price, -i.priority, i.cat, i.label))),
        past=tuple(
            sorted(
                p2.past, key=lambda i: (-i.price, -(i.time_ms or 0), -i.priority, i.cat, i.label)
            )
        ),
        view_pct=DEFAULT_VIEW_PCT if extras is None else extras.rules.view_pct,
        rule_version=_rule_version(rule_version, extras, p2),
    )
