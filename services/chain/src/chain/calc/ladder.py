"""`chain_ladder` 块：把三个链上块汇成梯度条目（规格 9.5，纯函数）。

只依赖契约里的块模型，不依赖各计算器的内部类型。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Final

from chain.calc.levels import liq_level
from chain.calc.mathx import clamp
from chain.rules import ChainLadderRules
from chain.rules.ladder import ChainLadderCat
from common.logging import get_logger
from contract import (
    BatchItem,
    BatchSide,
    CalibrationStatus,
    CexPositionsBlock,
    CexVenue,
    CostBand,
    HlLiqEvent,
    HlPositionsBlock,
    LadderBlock,
    LadderCategory,
    LadderDir,
    LadderItem,
    LadderSide,
    LiqBand,
    LiqEstBlock,
    LiqMapBin,
    LiqProfile,
    PositionSide,
    SmartEvent,
    SweptBand,
)

__all__ = ["build_chain_ladder"]

_log = get_logger(__name__)

Kv = tuple[tuple[str, str], ...]

_HOUR_MS: Final = 3_600_000
_DAY_H: Final = 24
_BILLION_IN_M: Final = 1_000
_MAX_PRIORITY: Final = 100
_NONE: Final = "—"
_UNCALIBRATED: Final = "未校准"
_VENUE_CN: Final[dict[CexVenue, str]] = {"binance": "币安", "bybit": "Bybit", "okx": "OKX"}
_PROFILE_CN: Final = {"short": "短线带", "major": "大级别带"}
_SIDE_CN: Final = {"long": "多头", "short": "空头", "unknown": "方向不明"}
_ACTION_CN: Final = {
    "open": "开仓", "add": "加仓", "reduce": "减仓", "close": "平仓", "flip": "反手",
}  # fmt: skip
_TAG_CN: Final = {"smart": "常盈利", "weak": "常亏损", "mm": "做市类", "neutral": "中性"}
_CONFIDENCE_CN: Final = {"high": "高", "mid": "中", "low": "低"}
_CALIBRATION_CN: Final[dict[CalibrationStatus, str]] = {
    "uncalibrated": _UNCALIBRATED,
    "calibrated": "已校准",
    "stale": "校准已过期，按未校准对待",
}
_BATCH_DIR: Final[dict[BatchSide, LadderDir]] = {"long": 1, "short": -1, "unknown": 0}
_BATCH_GONE: Final = ("cleared", "expired")
_EXIT_CN: Final = {
    ("reduce", "long"): "减多", ("close", "long"): "平多",
    ("reduce", "short"): "减空", ("close", "short"): "平空",
}  # fmt: skip
"""减仓与平仓的叫法；动作按它推动价格的方向归类，所以平多、减多算空方，平空、减空算多方。"""


def _usd(value: float) -> str:
    """价格：千分位，整数不带小数，否则 1 位。"""
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.1f}"


def _amount(millions: float) -> str:
    """百万美元 → "$12.4M" / "$1.32B"。"""
    if millions >= _BILLION_IN_M:
        return f"${millions / _BILLION_IN_M:.2f}B"
    return f"${millions:.1f}M"


class _Maker:
    """带着现价、规则与时刻造条目：统一处理优先级截断、强度、上下侧与回看窗口。"""

    def __init__(self, price: float | None, now_ms: int, rules: ChainLadderRules) -> None:
        self.price = price
        self.rules = rules
        self._since_ms = now_ms - rules.past_window_h * _HOUR_MS

    def in_window(self, ts_ms: int) -> bool:
        """已发生条目是否在回看窗口内。"""
        return ts_ms >= self._since_ms

    def _side(self, level: float) -> LadderSide:
        if self.price is None or level == self.price:
            return "neutral"
        return "resistance" if level > self.price else "support"

    def make(
        self,
        level: float,
        cat: ChainLadderCat,
        label: str,
        detail: str,
        priority: int,
        kv: Kv,
        amount_m: float | None,
        *,
        time_ms: int | None = None,
        direction: LadderDir | None = None,
    ) -> LadderItem:
        """`time_ms` 与 `direction` 只有已发生的条目才给。"""
        clamped = int(clamp(priority, 0, _MAX_PRIORITY))
        return LadderItem(
            price=level,
            cat=cat,
            label=label,
            detail=detail,
            strength="high" if clamped >= self.rules.strength_high_min else "med",
            priority=clamped,
            side=self._side(level),
            amount_m=amount_m,
            kv=kv,
            time_ms=time_ms,
            dir=direction,
        )


# ---------------------------------------------------------------- 未发生


def _hl_liq(maker: _Maker, hl: HlPositionsBlock) -> list[LadderItem]:
    price = maker.price
    if hl.liq_map is None or price is None:
        return []
    priorities = maker.rules.priority.hl_liq
    bins, width = hl.liq_map.bins, hl.liq_map.bin_usd

    def side_items(side: PositionSide, amount_of: Callable[[LiqMapBin], float]) -> list[LadderItem]:
        rows = [b for b in bins if amount_of(b) > 0]
        ranked = sorted(rows, key=lambda b: (-amount_of(b), b.px))
        return [
            maker.make(
                liq_level(row.px, width, price, side), "hl_liq",
                f"HL {_SIDE_CN[side]}清算位", "被追踪地址的真实强平价分布", priority,
                (("待清算额", _amount(amount_of(row))), ("户数", str(row.n)), ("口径", "实测")),
                amount_of(row),
            )
            for priority, row in zip(priorities, ranked, strict=False)
        ]  # fmt: skip

    return [
        *side_items("short", lambda b: b.short_usd_m),
        *side_items("long", lambda b: b.long_usd_m),
    ]


def _hl_cost(maker: _Maker, hl: HlPositionsBlock) -> list[LadderItem]:
    price = maker.price
    if hl.cost_bands is None or price is None:
        return []

    def mid(band: CostBand) -> float:
        return (band.lo + band.hi) / 2

    def total(band: CostBand) -> float:
        return round(band.long_usd_m + band.short_usd_m, 3)

    def item(band: CostBand, priority: int) -> LadderItem:
        kv = (
            ("区间", f"{_usd(band.lo)} – {_usd(band.hi)}"),
            ("多 / 空", f"{_amount(band.long_usd_m)} / {_amount(band.short_usd_m)}"),
            ("户数", str(band.n)),
            ("口径", "实测"),
        )
        return maker.make(
            mid(band), "hl_cost", "HL 成本带", band.state_label, priority, kv, total(band)
        )

    def side_items(rows: Sequence[CostBand]) -> list[LadderItem]:
        ranked = sorted(rows, key=lambda b: (-total(b), b.lo))
        priorities = maker.rules.priority.hl_cost
        return [item(band, p) for p, band in zip(priorities, ranked, strict=False)]

    above = [b for b in hl.cost_bands if mid(b) > price]
    return side_items(above) + side_items([b for b in hl.cost_bands if mid(b) <= price])


def _liq_est(maker: _Maker, block: LiqEstBlock) -> list[LadderItem]:
    priorities = maker.rules.priority

    def item(profile: LiqProfile, band: LiqBand) -> LadderItem:
        kv = (
            ("窗口", f"{profile.window_h / _DAY_H:g} 天"),
            ("杠杆假设", " / ".join(f"{w.lev:g}×" for w in profile.leverage)),
            ("覆盖场所", "、".join(_VENUE_CN[v] for v in block.venues_used) or _NONE),
            ("规则版本", block.rule_version),
            ("校准状态", _CALIBRATION_CN[block.calibration.status]),
        )
        bonus = priorities.liq_est_resonance_bonus if band.resonance else 0
        return maker.make(
            (band.px_lo + band.px_hi) / 2,
            "liq_est",
            f"{_PROFILE_CN[profile.id]}{_SIDE_CN[band.side]}清算（模型）",
            f"相对强度 {band.rel:.0f}" + ("，两档共振" if band.resonance else ""),
            priorities.liq_est[profile.id][band.strength] + bonus,
            kv,
            band.amount_m,
        )

    return [item(profile, band) for profile in block.profiles for band in profile.bands]


# ---------------------------------------------------------------- 已发生


def _hl_liq_past(maker: _Maker, event: HlLiqEvent, symbol: str) -> LadderItem:
    kv = (
        ("名义额", _amount(event.ntl_usd_m)),
        ("数量", f"{event.size_btc:g} {symbol}"),
        ("伤害", _NONE if event.damage_pct is None else f"{event.damage_pct:.0f}%"),
        ("口径", "实测"),
    )
    return maker.make(
        event.price, "hl_liq_past", f"HL {_SIDE_CN[event.side]}被强平", event.addr_short,
        maker.rules.priority.hl_liq_past, kv, event.ntl_usd_m,
        time_ms=event.ts_ms, direction=-1 if event.side == "long" else 1,
    )  # fmt: skip


def _smart_move(event: SmartEvent) -> tuple[str, LadderDir]:
    """（叫法, 方向）。`event.side` 对平仓是被平掉的那一侧，对其余动作是动作后持有的一侧。"""
    held: LadderDir = 1 if event.side == "long" else -1
    exit_word = _EXIT_CN.get((event.action, event.side))
    if exit_word is None:
        return ("做多" if held == 1 else "做空"), held
    return exit_word, -1 if held == 1 else 1


def _hl_smart(maker: _Maker, event: SmartEvent, hl: HlPositionsBlock) -> LadderItem:
    rules = maker.rules.priority.hl_smart
    base = rules.untagged if event.tag is None else rules.by_tag[event.tag]
    tag = "画像中" if event.tag is None else _TAG_CN[event.tag]
    word, direction = _smart_move(event)
    kv = (
        ("地址", event.addr_short),
        ("标签", tag),
        ("变动", _amount(event.delta_usd_m)),
        ("规则版本", hl.profile_rule_version),
        ("口径", "实测 · 实验规则"),
    )
    return maker.make(
        event.price, "hl_smart", f"{tag}{'鲸' if event.is_whale else ''}{word}",
        f"{_ACTION_CN[event.action]} {event.delta_btc:g} {hl.symbol}",
        base + (rules.whale_bonus if event.is_whale else 0), kv, event.delta_usd_m,
        time_ms=event.ts_ms, direction=direction,
    )  # fmt: skip


def _swept(maker: _Maker, row: SweptBand, block: LiqEstBlock) -> LadderItem:
    floor = "≥ " if row.actual_lower_bound else ""
    model = _UNCALIBRATED if row.model_usd_m is None else _amount(row.model_usd_m)
    kv = (
        ("实际强平额",
         _NONE if row.actual_usd_m is None else f"{floor}{_amount(row.actual_usd_m)}"),
        ("模型预计额", model),
        ("规则版本", block.rule_version),
    )  # fmt: skip
    return maker.make(
        row.px, "liq_est_swept", f"已扫{_SIDE_CN[row.side]}估算带（模型）",
        f"{_PROFILE_CN[row.profile]}，扫前相对强度 {row.rel:.0f}",
        maker.rules.priority.liq_est_swept, kv, row.model_usd_m,
        time_ms=row.ts_ms, direction=-1 if row.side == "long" else 1,
    )  # fmt: skip


def _batch(maker: _Maker, venue: CexVenue, item: BatchItem, cex: CexPositionsBlock) -> LadderItem:
    kv = (
        ("成本区", f"{_usd(item.cost_lo)} – {_usd(item.cost_hi)}"),
        ("留存", _NONE if item.retained_pct is None else f"{item.retained_pct:.0f}%"),
        ("状态", item.status_label),
        ("置信度", _CONFIDENCE_CN[item.confidence]),
        ("规则版本", cex.rule_version),
    )
    return maker.make(
        item.cost_mid, "cex_batch", f"{_VENUE_CN[venue]}{_SIDE_CN[item.side]}批次（估算）",
        f"不少于 {item.size_btc:,.0f} {cex.symbol}，{item.status_label}",
        maker.rules.priority.cex_batch[item.confidence], kv, item.size_usd_m,
        time_ms=item.first_ms, direction=_BATCH_DIR[item.side],
    )  # fmt: skip


def _past(
    maker: _Maker,
    hl: HlPositionsBlock | None,
    cex: CexPositionsBlock | None,
    liq_est: LiqEstBlock | None,
) -> list[LadderItem]:
    """四类已发生的条目，尚未按回看窗口过滤。"""
    items: list[LadderItem] = []
    if hl is not None:
        items += [_hl_liq_past(maker, e, hl.symbol) for e in hl.liq_events]
        items += [_hl_smart(maker, e, hl) for e in hl.smart_events]
    if liq_est is not None:
        items += [_swept(maker, row, liq_est) for row in liq_est.swept]
    if cex is not None:
        items += [
            _batch(maker, venue.venue, item, cex)
            for venue in cex.batches
            for item in venue.items
            if item.status not in _BATCH_GONE
        ]
    return items


def build_chain_ladder(
    *,
    price: float | None,
    hl: HlPositionsBlock | None,
    cex: CexPositionsBlock | None,
    liq_est: LiqEstBlock | None,
    now_ms: int,
    rules: ChainLadderRules,
) -> LadderBlock:
    """七个类别的条目；任一来源为 None 时只是少几类，不报错。

    对照基准：用契约样例的三个块与 `hl.price` 调用，结果应与 `contract.samples` 的 `chain_ladder`
    样例逐条相同（条目文案、优先级、kv 都以样例为准；样例里的动向只列了开仓与反手）。

    - `strength`：优先级 ≥ `strength_high_min` 为 high，否则 med。`side` 由条目价位与 `price` 比较。
    - `hl_liq`：每侧按待清算额从大到小，条数 = `priority.hl_liq` 的长度；价位取档的中点，
      现价落在档内时保证空头在上、多头在下（`chain.calc.levels`）。
    - `hl_cost`：按带中点分上下两侧，每侧按名义额从大到小，条数 = `priority.hl_cost` 的长度。
    - `liq_est`：两档的全部带，价位取中点；未校准时金额为 null。
    - 已发生的四类只取 `now_ms` 前 `past_window_h` 小时内的；`hl_smart` 五种动作都列，
      开多 / 加多 / 反手做多 / 平空 / 减空为多方，相反为空方，金额门槛是动向事件自己的 `min_usd`；
      `cex_batch` 只列在场的（不含已出清 / 已归档），窗口按 `first_ms` 判断。
    - `price` 为 None 时 `side` 一律 neutral，`hl_liq` / `hl_cost` 不输出。
    - 排序：upcoming 按 `(−price, −priority, cat, label)`；past 把 priority 换成 `time_ms`。
    """
    maker = _Maker(price, now_ms, rules)
    upcoming = [
        *(() if hl is None else (*_hl_liq(maker, hl), *_hl_cost(maker, hl))),
        *(() if liq_est is None else _liq_est(maker, liq_est)),
    ]
    happened = _past(maker, hl, cex, liq_est)
    past = [i for i in happened if i.time_ms is not None and maker.in_window(i.time_ms)]
    sources = {"hl": hl, "cex": cex, "liq_est": liq_est}
    _log.info(
        "chain_ladder_built",
        price=price,
        missing=[name for name, block in sources.items() if block is None],
        upcoming=len(upcoming),
        past=len(past),
        outside_window=len(happened) - len(past),
    )
    return LadderBlock(
        price=price,
        bucket_usd=rules.bucket_usd,
        view_pct=rules.view_pct,
        categories=tuple(
            LadderCategory(id=cat.id, name=cat.name, side=cat.side) for cat in rules.categories
        ),
        upcoming=tuple(sorted(upcoming, key=lambda i: (-i.price, -i.priority, i.cat, i.label))),
        past=tuple(sorted(past, key=lambda i: (-i.price, -(i.time_ms or 0), i.cat, i.label))),
        rule_version=rules.rule_version,
    )
