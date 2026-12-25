"""样例 ladder 的 P2 部分：`upcoming` 的箱体价位，`past` 的破位、已确认拐点、背离与套单成本区。

条目全部由 range / pivots 样例块与背离、套单种子（同样进了 sentinels 样例）汇成。
箱体进「未发生」一侧的口径（样例与计算器一致）：
- 有箱体的周期：上沿、VAH、POC、VAL、下沿五个价位，上下两个破位确认位，两个方向的 TP1 / TP2；
- 破位后的周期：还没命中的 TP1 / TP2。
"""

from __future__ import annotations

from typing import Final

from contract.ladder import LadderCategory, LadderDir, LadderItem, LadderSide
from contract.pivots import PivotsBlock
from contract.range import RangeBlock, RangeInfo
from contract.samples import sentinels_data as data
from contract.samples import structure_data as sd
from contract.samples import terminal_data as td
from contract.samples.sentinel_texts import fmt_mult, fmt_pct, fmt_span, fmt_usd
from contract.samples.structure_sample import ago_ms

_EDGE, _BRK, _POC, _VA, _TP1, _TP2 = sd.RANGE_PRIORITY
_LEVEL_ORDER: Final = ("large", "mid", "small")
_TF_CN: Final = {"4h": "4H", "1d": "日线", "1w": "周线"}
_VOL_CN: Final = {"thin": "缩量", "warm": "温和放量", "hot": "明显放量"}
Kv = tuple[tuple[str, str], ...]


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
    kv: Kv,
    *,
    time_ms: int | None = None,
    direction: LadderDir | None = None,
) -> LadderItem:
    return LadderItem(
        price=price,
        cat=cat,
        label=label,
        detail=detail,
        strength="high" if priority >= td.STRENGTH_HIGH_MIN_PRIORITY else "med",
        priority=priority,
        side=_side(price),
        amount_m=None,
        kv=kv,
        time_ms=time_ms,
        dir=direction,
    )


def _box_items(tf: str, info: RangeInfo, penalty: int) -> tuple[LadderItem, ...]:
    if info.high is None or info.low is None or info.width_usd is None:
        return ()
    width = info.width_usd
    kv: Kv = (("周期", tf), ("箱体", fmt_span(info.low, info.high)), ("箱宽", fmt_usd(width)))
    rows: list[tuple[float | None, str, str, int]] = [
        (info.high, "上沿", "动态箱体", _EDGE),
        (info.vah, "箱内 VAH", "箱内成交量分布", _VA),
        (info.poc, "箱内 POC", "箱内成交量分布", _POC),
        (info.val, "箱内 VAL", "箱内成交量分布", _VA),
        (info.low, "下沿", "动态箱体", _EDGE),
        (info.high + sd.CONFIRM_W * width, "向上破位确认位", "上沿 + 0.25 箱宽", _BRK),
        (info.low - sd.CONFIRM_W * width, "向下破位确认位", "下沿 − 0.25 箱宽", _BRK),
        (info.high + sd.TP1_W * width, "上破 TP1", "上沿 + 0.75 箱宽", _TP1),
        (info.high + sd.TP2_W * width, "上破 TP2", "上沿 + 1.15 箱宽", _TP2),
        (info.low - sd.TP1_W * width, "下破 TP1", "下沿 − 0.75 箱宽", _TP1),
        (info.low - sd.TP2_W * width, "下破 TP2", "下沿 − 1.15 箱宽", _TP2),
    ]
    return tuple(
        _item(price, "range", f"{tf} {label}", detail, priority - penalty, kv)
        for price, label, detail, priority in rows
        if price is not None
    )


def _pending_targets(tf: str, info: RangeInfo, penalty: int) -> tuple[LadderItem, ...]:
    brk = info.breakout
    if brk is None or brk.failed:
        return ()
    word = "上破" if brk.dir == 1 else "下破"
    kv: Kv = (
        ("周期", tf),
        ("破位确认位", fmt_usd(brk.brk_px)),
        ("已延伸", f"{fmt_mult(brk.ext_w)}箱宽"),
    )
    rows = ((brk.tp1, "TP1", brk.tp1_hit, _TP1), (brk.tp2, "TP2", brk.tp2_hit, _TP2))
    return tuple(
        _item(price, "range", f"{tf} {word} {name}", "破位目标位（未命中）", priority - penalty, kv)
        for price, name, hit, priority in rows
        if not hit
    )


def _breakout_items(tf: str, info: RangeInfo, penalty: int) -> tuple[LadderItem, ...]:
    brk, box = info.breakout, info.prev_range
    if brk is None or box is None or brk.vol_rel is None or brk.vol_tag is None:
        return ()
    word = "向上" if brk.dir == 1 else "向下"
    kv: Kv = (
        ("周期", tf),
        ("箱体", fmt_span(box.low, box.high)),
        ("量能", f"{fmt_mult(brk.vol_rel)}（{_VOL_CN[brk.vol_tag]}）"),
        ("状态", "已失败" if brk.failed else "跟踪中"),
    )
    return (
        _item(
            brk.brk_px, "breakout", f"{tf} {word}破位位", "破位确认位",
            sd.BREAKOUT_PRIORITY - penalty, kv, time_ms=brk.brk_ms, direction=brk.dir,
        ),
    )  # fmt: skip


def _pivot_items(pivots: PivotsBlock) -> tuple[LadderItem, ...]:
    """三级已确认拐点；同一价位在多级出现时只保留最大的一级，太早确认的不列。"""
    by_price: dict[float, LadderItem] = {}
    levels = {level.level: level for level in pivots.levels}
    for name in _LEVEL_ORDER:
        level = levels[name]
        for pivot in level.confirmed:
            if pivot.price in by_price:
                continue
            kind_cn = "高点" if pivot.kind == "high" else "低点"
            kv: Kv = (
                ("级别", f"{sd.PIVOT_CN[name]}（{_TF_CN[level.timeframe]}）"),
                ("确认倍数", f"{level.n:g} × ATR"),
                ("上一段", "—" if pivot.swing_pct is None else fmt_pct(pivot.swing_pct)),
            )
            by_price[pivot.price] = _item(
                pivot.price, "pivot", f"{sd.PIVOT_CN[name]}{kind_cn}", "已确认拐点",
                sd.PIVOT_PRIORITY[name], kv,
                time_ms=pivot.confirmed_ms, direction=-1 if pivot.kind == "high" else 1,
            )  # fmt: skip
    oldest_ms = ago_ms(sd.PAST_MAX_AGE_H)
    return tuple(i for i in by_price.values() if i.time_ms is not None and i.time_ms >= oldest_ms)


def _div_trap_items() -> tuple[LadderItem, ...]:
    direction, level, div_h, _ = sd.DIVERGENCE
    venue, _, zone_lo, zone_hi, entry_h, *_ = sd.TRAP
    verdict = "待确认（缩量）"
    return (
        _item(
            level, "div_trap", "看跌背离", f"CVD 背离（{verdict}）", sd.DIV_PRIORITY,
            (
                ("判定", verdict),
                ("量能", fmt_mult(data.DIVERGENCE.vol_rel)),
                ("前一极值", fmt_usd(data.DIVERGENCE.first_px)),
            ),
            time_ms=ago_ms(div_h), direction=-1 if direction < 0 else 1,
        ),
        _item(
            (zone_lo + zone_hi) / 2, "div_trap", f"{venue}多单成本区", "套单成本区（被套）",
            sd.TRAP_PRIORITY,
            (("场所", venue), ("成本区", fmt_span(zone_lo, zone_hi)), ("状态", "被套"),
             ("强度", "中")),
            time_ms=ago_ms(entry_h), direction=-1,
        ),
    )  # fmt: skip


def p2_categories() -> tuple[LadderCategory, ...]:
    """P2 新增的四个类别。"""
    return tuple(
        LadderCategory.model_validate({"id": cat_id, "name": name, "side": side})
        for cat_id, name, side in sd.LADDER_P2_CATEGORIES
    )


def p2_upcoming(block: RangeBlock) -> tuple[LadderItem, ...]:
    """`range` 类别的未发生条目。"""
    penalty = sd.RANGE_1H_PENALTY
    return (
        _box_items("4H", block.range_4h, 0)
        + _pending_targets("4H", block.range_4h, 0)
        + _box_items("1H", block.range_1h, penalty)
        + _pending_targets("1H", block.range_1h, penalty)
    )


def p2_past(block: RangeBlock, pivots: PivotsBlock) -> tuple[LadderItem, ...]:
    """已发生一侧的全部条目（未排序）。"""
    return (
        _breakout_items("4H", block.range_4h, 0)
        + _breakout_items("1H", block.range_1h, sd.RANGE_1H_PENALTY)
        + _pivot_items(pivots)
        + _div_trap_items()
    )
