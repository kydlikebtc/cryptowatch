"""梯度图 1.1 的 P2 条目（P2 规格第 5 节）：箱体价位、已发生的背离 / 套单 / 拐点 / 破位。

签名在地基阶段定稿。纯函数：不碰时钟、网络、库；时刻只取 `LadderExtras.now_ms`。

口径（自定基线，优先级与保留时长都在规则 `ladder` 里）：
- 未发生 `range`：箱内的周期出上沿 / 箱内 VAH / POC / VAL / 下沿、上下两个破位确认位、两个方向的
  TP1 / TP2；破位后（未失败）的周期只出还没命中的 TP1 / TP2。价位 ≤ 0 的不出。
  新箱体旁边还有旧破位在跟踪（`RangeInfo.prior_breakout`）时，它没命中的目标位以「前次」另列，
  并写明是哪个箱体的，免得与新箱体自己的 TP1 / TP2 混在一起。
- 已发生 `breakout`：每次破位的确认位（时刻 = 破位那根收盘），以及已命中的 TP1 / TP2
  （时刻 = 命中那根收盘）；方向取破位方向。判失败之后才命中的，状态里写明「失败后才到达」。
- 已发生 `pivot`：三级已确认拐点，时刻 = 确认时刻；高点方向 -1、低点 +1；同价位只留最大一级。
- 已发生 `div_trap`：背离取第二个极值价、时刻 = 出现时刻，已失效（expired）的不出；
  套单取成本区中点、时刻 = 进场那根收盘，方向 = 价格离开成本区的方向（还在区内为 0）；
  进场那根缺了几分钟买卖量的，明细里写明覆盖率。
- 1H 的箱体与破位条目，优先级一律减 `range_1h_penalty`。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from common.logging import get_logger
from contract import (
    Breakout,
    LadderCategory,
    LadderDir,
    LadderItem,
    LadderSide,
    PivotsBlock,
    PrevRange,
    RangeInfo,
    RangeTimeframe,
)
from market.calc._levels import breakout_levels
from market.calc.states import BreakoutTrack
from market.calc.types_p2 import LadderExtras
from market.domain_p2 import Divergence, Trap
from market.rules.structure_model import BreakoutRules, LadderP2Rules
from market.sentinel.texts import (
    ACCUMULATING,
    DIVERGENCE_LABELS,
    FLOW_COVERAGE,
    PIVOT_KIND_LABELS,
    PIVOT_LEVEL_LABELS,
    TF_LABELS,
    TRAP_SIDE_LABELS,
    TRAP_STATUS_LABELS,
    TRAP_STRENGTH_LABELS,
    VENUE_LABELS,
    VERDICT_LABELS,
    VOL_TAG_LABELS,
    fmt_mult,
    fmt_pct,
    fmt_usd,
)

__all__ = ["P2Items", "p2_items"]

_log = get_logger(__name__)

_HOUR_MS: Final = 3_600_000
_MIN_PRIORITY: Final = 0
_MAX_PRIORITY: Final = 100
_CAT_RANGE: Final = "range"
_CAT_DIV_TRAP: Final = "div_trap"
_CAT_PIVOT: Final = "pivot"
_CAT_BREAKOUT: Final = "breakout"
_TIMEFRAMES: Final[tuple[RangeTimeframe, ...]] = ("4h", "1h")
_PENALIZED: Final[RangeTimeframe] = "1h"
_DIRS: Final[tuple[Literal[1], Literal[-1]]] = (1, -1)
_BREAK_WORD: Final = {1: "上破", -1: "下破"}
_DIR_WORD: Final = {1: "向上", -1: "向下"}
_EDGE_WORD: Final = {1: "上沿 +", -1: "下沿 −"}

Kv = tuple[tuple[str, str], ...]
_RangeKey = Literal["edge", "brk", "poc", "va", "tp1", "tp2"]


@dataclass(frozen=True, slots=True)
class P2Items:
    """P2 贡献给梯度图的三部分；默认全空（即 1.0 的行为）。

    Attributes:
        categories: 规则 `ladder.categories` 里的类别，顺序同规则文件
            （range 在 upcoming 侧；div_trap / pivot / breakout 在 past 侧）。
        upcoming: `range` 类别的条目（顺序不限，由 `build_ladder_block` 统一排序）。
        past: 已发生条目，按 `time_ms` 降序、同刻按优先级降序；每条都带 `time_ms` 与 `dir`。
    """

    categories: tuple[LadderCategory, ...] = ()
    upcoming: tuple[LadderItem, ...] = ()
    past: tuple[LadderItem, ...] = ()


@dataclass(frozen=True, slots=True)
class _Maker:
    """带着现价与规则造条目：统一处理优先级截断、强度与 side。"""

    price: float | None
    rules: LadderP2Rules

    def _side(self, level: float) -> LadderSide:
        if self.price is None or level == self.price:
            return "neutral"
        return "resistance" if level > self.price else "support"

    def make(
        self, level: float, cat: str, label: str, detail: str, priority: int, kv: Kv,
        *, time_ms: int | None = None, direction: LadderDir | None = None,
    ) -> LadderItem:  # fmt: skip
        clamped = max(_MIN_PRIORITY, min(_MAX_PRIORITY, priority))
        return LadderItem(
            price=level,
            cat=cat,
            label=label,
            detail=detail,
            strength="high" if clamped >= self.rules.strength_high_min else "med",
            priority=clamped,
            side=self._side(level),
            amount_m=None,
            kv=kv,
            time_ms=time_ms,
            dir=direction,
        )

    def penalty(self, timeframe: RangeTimeframe) -> int:
        """该周期的条目要减掉的优先级。"""
        return self.rules.range_1h_penalty if timeframe == _PENALIZED else 0


# ---------------------------------------------------------------- 未发生：箱体价位
def _box_rows(
    info: RangeInfo, high: float, low: float, brk: BreakoutRules, prio: Mapping[_RangeKey, int]
) -> tuple[tuple[float | None, str, str, int], ...]:
    """箱内周期的全部价位：(价位, 标签, 说明, 优先级)。"""
    rows: list[tuple[float | None, str, str, int]] = [
        (high, "上沿", "动态箱体", prio["edge"]),
        (info.vah, "箱内 VAH", "箱内成交量分布", prio["va"]),
        (info.poc, "箱内 POC", "箱内成交量分布", prio["poc"]),
        (info.val, "箱内 VAL", "箱内成交量分布", prio["va"]),
        (low, "下沿", "动态箱体", prio["edge"]),
    ]
    for direction in _DIRS:
        levels = breakout_levels(high, low, direction, brk)
        edge, word = _EDGE_WORD[direction], _BREAK_WORD[direction]
        rows += [
            (levels.brk_px, f"{_DIR_WORD[direction]}破位确认位",
             f"{edge} {brk.confirm_w:g} 箱宽", prio["brk"]),
            (levels.tp1, f"{word} TP1", f"{edge} {brk.tp1_w:g} 箱宽", prio["tp1"]),
            (levels.tp2, f"{word} TP2", f"{edge} {brk.tp2_w:g} 箱宽", prio["tp2"]),
        ]  # fmt: skip
    return tuple(rows)


def _box_items(
    maker: _Maker, timeframe: RangeTimeframe, info: RangeInfo, brk: BreakoutRules
) -> tuple[LadderItem, ...]:
    if not info.in_range or info.high is None or info.low is None:
        return ()
    tf = TF_LABELS[timeframe]
    kv: Kv = (
        ("周期", tf),
        ("箱体", f"{fmt_usd(info.low)} – {fmt_usd(info.high)}"),
        ("箱宽", fmt_usd(info.high - info.low)),
    )
    penalty = maker.penalty(timeframe)
    rows = _box_rows(info, info.high, info.low, brk, maker.rules.range_priority)
    return tuple(
        maker.make(level, _CAT_RANGE, f"{tf} {label}", detail, priority - penalty, kv)
        for level, label, detail, priority in rows
        if level is not None and level > 0
    )


def _pending_targets(
    maker: _Maker, timeframe: RangeTimeframe, brk: Breakout | None, box: PrevRange | None = None
) -> tuple[LadderItem, ...]:
    """破位后流程里还没命中的目标位；破位已失败则不出。

    `box` 只给「新箱体旁边仍在跟踪的旧破位」用：它原来的箱体，写进标签（前次）与明细。
    """
    if brk is None or brk.failed:
        return ()
    tf, prio, penalty = TF_LABELS[timeframe], maker.rules.range_priority, maker.penalty(timeframe)
    word = _BREAK_WORD[brk.dir] if box is None else f"前次{_BREAK_WORD[brk.dir]}"
    origin: Kv = () if box is None else (("箱体", f"{fmt_usd(box.low)} – {fmt_usd(box.high)}"),)
    kv: Kv = (
        ("周期", tf),
        *origin,
        ("破位确认位", fmt_usd(brk.brk_px)),
        ("已延伸", f"{fmt_mult(brk.ext_w)}箱宽"),
    )
    rows = ((brk.tp1, "TP1", brk.tp1_hit, prio["tp1"]), (brk.tp2, "TP2", brk.tp2_hit, prio["tp2"]))
    return tuple(
        maker.make(
            level, _CAT_RANGE, f"{tf} {word} {name}", "破位目标位（未命中）",
            priority - penalty, kv,
        )
        for level, name, hit, priority in rows
        if not hit and level > 0
    )  # fmt: skip


def _upcoming(maker: _Maker, extras: LadderExtras) -> tuple[LadderItem, ...]:
    block = extras.range_block
    if block is None:
        return ()
    items: tuple[LadderItem, ...] = ()
    for timeframe, info in zip(_TIMEFRAMES, (block.range_4h, block.range_1h), strict=True):
        items += _box_items(maker, timeframe, info, extras.breakout)
        items += _pending_targets(maker, timeframe, info.breakout)
        prior = info.prior_breakout
        if prior is not None:
            items += _pending_targets(maker, timeframe, prior.breakout, prior.range)
    return items


# ---------------------------------------------------------------- 已发生：破位与目标
def _track_status(track: BreakoutTrack, hit_ms: int | None = None) -> str:
    """这次破位的现状；`hit_ms` 给目标位那一条用：判失败之后才碰到的要写明，免得读成走成了。"""
    if track.failed_ms is not None:
        late = hit_ms is not None and track.failed_ms < hit_ms
        return "已失败（失败后才到达）" if late else "已失败"
    return "跟踪中" if track.ended_ms is None else "已结束"


def _track_items(maker: _Maker, track: BreakoutTrack) -> tuple[LadderItem, ...]:
    tf, rules, penalty = TF_LABELS[track.timeframe], maker.rules, maker.penalty(track.timeframe)
    volume = (
        ACCUMULATING
        if track.vol_rel is None or track.vol_tag is None
        else f"{fmt_mult(track.vol_rel)}（{VOL_TAG_LABELS[track.vol_tag]}）"
    )
    base: Kv = (
        ("周期", tf),
        ("箱体", f"{fmt_usd(track.low)} – {fmt_usd(track.high)}"),
        ("量能", volume),
    )
    items = [
        maker.make(
            track.brk_px, _CAT_BREAKOUT, f"{tf} {_DIR_WORD[track.dir]}破位位", "破位确认位",
            rules.breakout_priority - penalty, (*base, ("状态", _track_status(track))),
            time_ms=track.brk_ms, direction=track.dir,
        )
    ]  # fmt: skip
    targets = (("TP1", track.tp1, track.tp1_hit_ms), ("TP2", track.tp2, track.tp2_hit_ms))
    for name, level, hit_ms in targets:
        if hit_ms is None or level <= 0:
            continue
        items.append(
            maker.make(
                level, _CAT_BREAKOUT, f"{tf} {_BREAK_WORD[track.dir]} {name} 命中",
                "破位目标位（已命中）", rules.target_hit_priority - penalty,
                (*base, ("状态", _track_status(track, hit_ms))),
                time_ms=hit_ms, direction=track.dir,
            )
        )  # fmt: skip
    return tuple(items)


# ---------------------------------------------------------------- 已发生：拐点
def _pivot_items(maker: _Maker, pivots: PivotsBlock | None) -> tuple[LadderItem, ...]:
    """三级已确认拐点；同一价位在多级出现时只保留最大的一级。"""
    if pivots is None:
        return ()
    by_price: dict[float, LadderItem] = {}
    for level in reversed(pivots.levels):  # 契约保证固定三级、small → large；这里从大到小
        name = level.level
        for point in level.confirmed:
            if point.price in by_price:
                continue
            kv: Kv = (
                ("级别", f"{PIVOT_LEVEL_LABELS[name]}（{TF_LABELS[level.timeframe]}）"),
                ("确认倍数", f"{level.n:g} × ATR"),
                ("上一段", "—" if point.swing_pct is None else fmt_pct(point.swing_pct)),
            )
            by_price[point.price] = maker.make(
                point.price, _CAT_PIVOT,
                f"{PIVOT_LEVEL_LABELS[name]}{PIVOT_KIND_LABELS[point.kind]}", "已确认拐点",
                maker.rules.pivot_priority[name], kv,
                time_ms=point.confirmed_ms, direction=-1 if point.kind == "high" else 1,
            )  # fmt: skip
    return tuple(by_price.values())


# ---------------------------------------------------------------- 已发生：背离与套单
def _divergence_item(maker: _Maker, div: Divergence) -> LadderItem:
    verdict = VERDICT_LABELS[div.verdict]
    kv: Kv = (
        ("判定", verdict),
        ("量能", ACCUMULATING if div.vol_rel is None else fmt_mult(div.vol_rel)),
        ("前一极值", fmt_usd(div.first_px)),
    )
    return maker.make(
        div.second_px, _CAT_DIV_TRAP, DIVERGENCE_LABELS[div.kind], f"CVD 背离（{verdict}）",
        maker.rules.divergence_priority, kv, time_ms=div.detected_ms, direction=div.dir,
    )  # fmt: skip


def _trap_dir(trap: Trap) -> LadderDir:
    """价格离开成本区的方向：多单浮盈 / 空单被套 = 向上，多单被套 / 空单浮盈 = 向下，其余 0。"""
    status = trap.status if trap.status != "archived" else trap.prev_status
    if status == "in_profit":
        return 1 if trap.side == "long" else -1
    if status in ("trapped", "tentative"):
        return -1 if trap.side == "long" else 1
    return 0


def _trap_item(maker: _Maker, trap: Trap) -> LadderItem:
    status, coverage = TRAP_STATUS_LABELS[trap.status], trap.flow_coverage
    kv: Kv = (
        ("场所", VENUE_LABELS[trap.venue]),
        ("成本区", f"{fmt_usd(trap.zone_lo)} – {fmt_usd(trap.zone_hi)}"),
        ("状态", status),
        ("强度", ACCUMULATING if trap.strength is None else TRAP_STRENGTH_LABELS[trap.strength]),
        *(() if coverage is None else ((FLOW_COVERAGE, f"{coverage:.1%}"),)),
    )
    return maker.make(
        (trap.zone_lo + trap.zone_hi) / 2, _CAT_DIV_TRAP,
        f"{VENUE_LABELS[trap.venue]}{TRAP_SIDE_LABELS[trap.side]}成本区", f"套单成本区（{status}）",
        maker.rules.trap_priority, kv, time_ms=trap.detected_ms, direction=_trap_dir(trap),
    )  # fmt: skip


def _past(maker: _Maker, extras: LadderExtras) -> tuple[LadderItem, ...]:
    items: list[LadderItem] = []
    for track in extras.breakouts:
        items.extend(_track_items(maker, track))
    items.extend(_pivot_items(maker, extras.pivots))
    items.extend(_divergence_item(maker, d) for d in extras.divergences if d.verdict != "expired")
    items.extend(_trap_item(maker, t) for t in extras.traps if t.zone_lo + t.zone_hi > 0)
    return _recent_first(items, extras.now_ms - round(extras.rules.past_max_age_h * _HOUR_MS))


def _recent_first(items: Iterable[LadderItem], cutoff_ms: int) -> tuple[LadderItem, ...]:
    """丢掉早于 `cutoff_ms` 的条目，其余按时刻降序、同刻按优先级降序（再按类别、标签、价位）。"""
    kept = [item for item in items if item.time_ms is not None and item.time_ms >= cutoff_ms]
    return tuple(
        sorted(kept, key=lambda i: (-(i.time_ms or 0), -i.priority, i.cat, i.label, i.price))
    )


def _categories(rules: LadderP2Rules) -> tuple[LadderCategory, ...]:
    return tuple(
        LadderCategory(id=cat_id, name=cat.name, side=cat.side)
        for cat_id, cat in rules.categories.items()
    )


def _count(items: Sequence[LadderItem]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        counts[item.cat] = counts.get(item.cat, 0) + 1
    return counts


def p2_items(price: float | None, extras: LadderExtras) -> P2Items:
    """由 P2 的结构输入生成梯度图条目（各输入的取法见 `LadderExtras` 的字段说明）。

    - `upcoming` 条目的 `side`：价位高于 `price` 为 resistance、低于为 support，相等或 `price` 为
      None 时 neutral；`past` 条目的 `side` 同样按价位与 `price` 比较，方向另看 `dir`
      （1 看涨 / -1 看跌 / 0 中性）。
    - 优先级取 `extras.rules` 里各类的基数（1H 箱体的条目减 `range_1h_penalty`），截断到 [0, 100]；
      `strength`：优先级 ≥ `extras.rules.strength_high_min` 为 high，否则 med。
    - `past` 丢掉 `time_ms` 早于 `extras.now_ms − past_max_age_h` 小时的条目。
    - 某类输入为空 / None 时类别仍然列出，只是没有条目。
    """
    maker = _Maker(price, extras.rules)
    upcoming = _upcoming(maker, extras)
    past = _past(maker, extras)
    _log.debug(
        "ladder_p2_items",
        now_ms=extras.now_ms,
        price=price,
        has_range=extras.range_block is not None,
        has_pivots=extras.pivots is not None,
        breakouts=len(extras.breakouts),
        divergences=len(extras.divergences),
        traps=len(extras.traps),
        upcoming=len(upcoming),
        past=_count(past),
    )
    return P2Items(categories=_categories(extras.rules), upcoming=upcoming, past=past)
