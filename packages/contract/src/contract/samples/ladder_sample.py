"""样例 ladder 块：P1 的结构 / 期权 / 挂单墙价位，加 P2 的箱体、破位、拐点、背离与套单。"""

from __future__ import annotations

from typing import Final

from contract.derivatives import DerivativesBlock, SpotVenue, Wall
from contract.ladder import LadderBlock, LadderCategory, LadderItem, LadderSide
from contract.options import OptionLevel, OptionsBlock
from contract.pivots import PivotsBlock
from contract.range import RangeBlock
from contract.samples import structure_data as sd
from contract.samples import terminal_data as td
from contract.samples.ladder_p2_sample import p2_categories, p2_past, p2_upcoming
from contract.structure import NakedPoc, StructureBlock, VpLevels

_PERIOD_CN: Final = {"month": "月", "week": "周", "day": "日"}
_PERIOD_BASE: Final = {"month": 88, "week": 74, "day": 60}
_POC_BONUS: Final = 6
_PREV_PENALTY: Final = 8
_NAKED_BASE: Final = {"month": 84, "week": 70, "day": 56}
_OPTION_BASE: Final = 45
_OPTION_SHARE_WEIGHT: Final = 80
_CHAIN_LEVEL_PRIORITY: Final = 66
_WALL_PRIORITY: Final = {"stable": 52, "new": 40}
_SPOT_CN: Final[dict[SpotVenue, str]] = {"binance": "币安现货", "coinbase": "Coinbase 现货"}
_MAX_PRIORITY: Final = 100


def _side(price: float) -> LadderSide:
    if price > td.PRICE:
        return "resistance"
    return "support" if price < td.PRICE else "neutral"


def _item(
    price: float,
    cat: str,
    label: str,
    detail: str,
    priority: int,
    kv: tuple[tuple[str, str], ...],
    amount_m: float | None = None,
    side: LadderSide | None = None,
) -> LadderItem:
    capped = min(_MAX_PRIORITY, priority)
    return LadderItem(
        price=price,
        cat=cat,
        label=label,
        detail=detail,
        strength="high" if capped >= td.STRENGTH_HIGH_MIN_PRIORITY else "med",
        priority=capped,
        side=side or _side(price),
        amount_m=amount_m,
        kv=kv,
    )


def _vp_items(period: str, which: str, levels: VpLevels | None) -> tuple[LadderItem, ...]:
    if levels is None:
        return ()
    cn = _PERIOD_CN[period]
    prefix = cn if which == "cur" else f"上{cn}"
    base = _PERIOD_BASE[period] - (_PREV_PENALTY if which == "prev" else 0)
    kv = (
        ("周期", "当前" if which == "cur" else "上一个完整周期"),
        ("档宽", f"${levels.bin_usd:.0f}"),
        ("成交量", f"{levels.volume_btc:,.0f} 币"),
        ("口径", f"合成成交量（{'+'.join(td.VENUES_USED)}）"),
    )
    lines = (("VAH", levels.vah, 0), ("POC", levels.poc, _POC_BONUS), ("VAL", levels.val, 0))
    return tuple(
        _item(price, "structure", f"{prefix} {name}", "成交量分布", base + bonus, kv)
        for name, price, bonus in lines
    )


def _structure_items(block: StructureBlock) -> tuple[LadderItem, ...]:
    items: tuple[LadderItem, ...] = ()
    for period in ("month", "week", "day"):
        pair = getattr(block.vp, period)
        items += _vp_items(period, "cur", pair.cur) + _vp_items(period, "prev", pair.prev)
    return items


def _naked_item(poc: NakedPoc) -> LadderItem:
    cn = _PERIOD_CN[poc.period]
    kv = (("周期", f"{cn}线"), ("距今", f"{poc.age_periods} 个{cn}"), ("状态", "此后未被触及"))
    return _item(poc.price, "naked_poc", f"裸 POC（{cn}）", "未回测", _NAKED_BASE[poc.period], kv)


def _option_item(level: OptionLevel, shares: dict[str, float]) -> LadderItem:
    if level.expiry is None:
        kv: tuple[tuple[str, str], ...] = (("口径", "全链"), ("来源", "Deribit"))
        return _item(level.price, "options", level.label, "全链 Gamma", _CHAIN_LEVEL_PRIORITY, kv)
    share = shares[level.expiry]
    kv = (("交割日", level.expiry), ("OI 占比", f"{share * 100:.1f}%"), ("来源", "Deribit"))
    priority = _OPTION_BASE + round(_OPTION_SHARE_WEIGHT * share)
    return _item(level.price, "options", level.label, "期权位", priority, kv)


def _wall_item(venue: SpotVenue, wall: Wall) -> LadderItem:
    """一堵现货挂单墙；两家在同一价位都有墙时各留一条。方向以订单簿的买卖侧为准。"""
    is_ask, spot = wall.side == "ask", _SPOT_CN[venue]
    kv = (
        ("挂单量", f"{wall.btc:,.1f} 币"),
        ("持续性", "稳" if wall.persistence == "stable" else "新"),
        ("场所", spot),
    )
    return _item(
        wall.price,
        "orderbook",
        f"{spot}{'卖墙' if is_ask else '买墙'}",
        "现货挂单墙",
        _WALL_PRIORITY[wall.persistence],
        kv,
        amount_m=wall.usd_m,
        side="resistance" if is_ask else "support",
    )


def build_ladder_from(
    structure: StructureBlock,
    options: OptionsBlock,
    derivatives: DerivativesBlock,
    range_block: RangeBlock,
    pivots: PivotsBlock,
) -> LadderBlock:
    """由五个块组装 ladder 样例；upcoming 按价格降序、同价按优先级降序，past 同价按时间降序。"""
    shares = {row.expiry: row.oi_share for row in options.expiries}
    items = (
        _structure_items(structure)
        + tuple(_naked_item(poc) for poc in structure.naked_pocs)
        + tuple(_option_item(level, shares) for level in options.levels)
        + tuple(_wall_item(row.venue, wall) for row in derivatives.spot for wall in row.walls)
        + p2_upcoming(range_block)
    )
    past = p2_past(range_block, pivots)
    return LadderBlock(
        price=td.PRICE,
        bucket_usd=td.LADDER_BUCKET_USD,
        categories=tuple(
            LadderCategory(id=cat_id, name=name, side="upcoming")
            for cat_id, name in td.LADDER_CATEGORIES
        )
        + p2_categories(),
        upcoming=tuple(sorted(items, key=lambda i: (-i.price, -i.priority, i.cat, i.label))),
        past=tuple(sorted(past, key=lambda i: (-i.price, -(i.time_ms or 0), i.cat, i.label))),
        view_pct=sd.LADDER_VIEW_PCT,
        rule_version=f"{td.RULE_VERSION}+{sd.STRUCTURE_RULE_VERSION}",
    )
