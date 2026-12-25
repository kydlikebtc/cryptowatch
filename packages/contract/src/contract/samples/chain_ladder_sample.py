"""P3 样例：chain_ladder 块。条目全部由 hl_positions / cex_positions / liq_est 三个样例块汇成。

类别、优先级与 `chain_ladder_v1.json` 的默认值一致；估算类没有校准，金额一律为 null。
"""

from __future__ import annotations

from typing import Final

from contract.cex_positions import BatchItem, BatchSide, CexPositionsBlock
from contract.chain_base import CexVenue, PositionSide
from contract.hl_positions import CostBand, HlPositionsBlock, LiqMapBin, SmartEvent
from contract.ladder import LadderBlock, LadderCategory, LadderDir, LadderItem, LadderSide
from contract.liq_est import LiqEstBlock, LiqProfile
from contract.samples import chain_data as cd
from contract.samples import terminal_data as td
from contract.samples.cex_sample import build_cex_positions_block
from contract.samples.data import GENERATED_MS
from contract.samples.hl_sample import build_hl_positions_block, liq_level
from contract.samples.liq_est_sample import build_liq_est_block
from contract.samples.sentinels_sample import usd

Kv = tuple[tuple[str, str], ...]
VENUE_CN: Final[dict[CexVenue, str]] = {"binance": "币安", "bybit": "Bybit", "okx": "OKX"}
PROFILE_CN: Final = {"short": "短线带", "major": "大级别带"}
SIDE_CN: Final = {"long": "多头", "short": "空头", "unknown": "方向不明"}
ACTION_CN: Final = {
    "open": "开仓", "add": "加仓", "reduce": "减仓", "close": "平仓", "flip": "反手",
}  # fmt: skip
_EXIT_CN: Final = {
    ("reduce", "long"): "减多", ("close", "long"): "平多",
    ("reduce", "short"): "减空", ("close", "short"): "平空",
}  # fmt: skip
TAG_CN: Final = {"smart": "常盈利", "weak": "常亏损", "mm": "做市类", "neutral": "中性"}
CONFIDENCE_CN: Final = {"high": "高", "mid": "中", "low": "低"}
UNCALIBRATED: Final = "未校准"
_MIN_PAST_MS: Final = GENERATED_MS - 72 * 3_600_000

CATEGORIES: Final = (
    ("hl_liq", "HL 清算密集位（实测）", "upcoming"),
    ("hl_cost", "HL 成本带（实测）", "upcoming"),
    ("liq_est", "清算估算带（模型）", "upcoming"),
    ("hl_liq_past", "HL 大户强平", "past"),
    ("hl_smart", "聪明钱动向（实验规则）", "past"),
    ("liq_est_swept", "已扫的估算带", "past"),
    ("cex_batch", "CEX 估算批次", "past"),
)
# 同侧按名义额从大到小的优先级
_HL_LIQ_PRIORITY: Final = (82, 78, 74, 70, 66)
_HL_COST_PRIORITY: Final = (72, 68, 64)
_LIQ_EST_PRIORITY: Final = {
    ("short", "high"): 66, ("short", "med"): 54, ("major", "high"): 72, ("major", "med"): 58,
}  # fmt: skip
_RESONANCE_BONUS: Final = 4
_HL_LIQ_PAST_PRIORITY: Final = 74
_HL_SMART_PRIORITY: Final = {"smart": 68, "weak": 56, "mm": 46, "neutral": 52, None: 52}
_WHALE_BONUS: Final = 6
_SWEPT_PRIORITY: Final = 46
_BATCH_DIR: Final[dict[BatchSide, LadderDir]] = {"long": 1, "short": -1, "unknown": 0}
_BATCH_PRIORITY: Final = {"high": 64, "mid": 56, "low": 46}


def usd_amount(millions: float) -> str:
    """百万美元 → "$12.4M" / "$1.32B"。"""
    return f"${millions / 1000:.2f}B" if millions >= 1000 else f"${millions:.1f}M"


def _side(price: float) -> LadderSide:
    if price > cd.HL_MARK:
        return "resistance"
    return "support" if price < cd.HL_MARK else "neutral"


def _item(
    price: float,
    cat: str,
    label: str,
    detail: str,
    priority: int,
    kv: Kv,
    amount_m: float | None = None,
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
        amount_m=amount_m,
        kv=kv,
        time_ms=time_ms,
        dir=direction,
    )


def _hl_liq_items(hl: HlPositionsBlock) -> list[LadderItem]:
    if hl.liq_map is None:  # pragma: no cover - 样例恒有
        return []

    def side_items(
        rows: list[tuple[LiqMapBin, float]], word: str, side: PositionSide
    ) -> list[LadderItem]:
        ranked = sorted(rows, key=lambda r: (-r[1], r[0].px))[: len(_HL_LIQ_PRIORITY)]
        return [
            _item(
                liq_level(row.px, side), "hl_liq", f"HL {word}清算位",
                "被追踪地址的真实强平价分布", priority,
                (("待清算额", usd_amount(amount)), ("户数", str(row.n)), ("口径", "实测")), amount,
            )
            for priority, (row, amount) in zip(_HL_LIQ_PRIORITY, ranked, strict=False)
        ]  # fmt: skip

    bins = hl.liq_map.bins
    shorts = [(b, b.short_usd_m) for b in bins if b.short_usd_m > 0]
    longs = [(b, b.long_usd_m) for b in bins if b.long_usd_m > 0]
    return side_items(shorts, "空头", "short") + side_items(longs, "多头", "long")


def _hl_cost_items(hl: HlPositionsBlock) -> list[LadderItem]:
    def mid(band: CostBand) -> float:
        return (band.lo + band.hi) / 2

    def side_items(rows: list[CostBand]) -> list[LadderItem]:
        ranked = sorted(rows, key=lambda b: (-(b.long_usd_m + b.short_usd_m), b.lo))
        return [
            _item(
                mid(b), "hl_cost", "HL 成本带", b.state_label, priority,
                (
                    ("区间", f"{usd(b.lo)} – {usd(b.hi)}"),
                    ("多 / 空", f"{usd_amount(b.long_usd_m)} / {usd_amount(b.short_usd_m)}"),
                    ("户数", str(b.n)),
                    ("口径", "实测"),
                ),
                round(b.long_usd_m + b.short_usd_m, 3),
            )
            for priority, b in zip(_HL_COST_PRIORITY, ranked, strict=False)
        ]  # fmt: skip

    bands = hl.cost_bands or ()
    above = [b for b in bands if mid(b) > cd.HL_MARK]
    return side_items(above) + side_items([b for b in bands if mid(b) <= cd.HL_MARK])


def _liq_est_items(block: LiqEstBlock) -> list[LadderItem]:
    def kv(profile: LiqProfile) -> Kv:
        return (
            ("窗口", f"{profile.window_h / 24:.0f} 天"),
            ("杠杆假设", " / ".join(f"{w.lev:.0f}×" for w in profile.leverage)),
            ("覆盖场所", "、".join(VENUE_CN[v] for v in block.venues_used)),
            ("规则版本", block.rule_version),
            ("校准状态", UNCALIBRATED),
        )

    return [
        _item(
            (band.px_lo + band.px_hi) / 2, "liq_est",
            f"{PROFILE_CN[profile.id]}{SIDE_CN[band.side]}清算（模型）",
            f"相对强度 {band.rel:.0f}" + ("，两档共振" if band.resonance else ""),
            _LIQ_EST_PRIORITY[(profile.id, band.strength)]
            + (_RESONANCE_BONUS if band.resonance else 0),
            kv(profile), band.amount_m,
        )
        for profile in block.profiles
        for band in profile.bands
    ]  # fmt: skip


def _hl_liq_past(hl: HlPositionsBlock) -> list[LadderItem]:
    return [
        _item(
            event.price, "hl_liq_past", f"HL {SIDE_CN[event.side]}被强平", event.addr_short,
            _HL_LIQ_PAST_PRIORITY,
            (
                ("名义额", usd_amount(event.ntl_usd_m)),
                ("数量", f"{event.size_btc:g} BTC"),
                ("伤害", "—" if event.damage_pct is None else f"{event.damage_pct:.0f}%"),
                ("口径", "实测"),
            ),
            event.ntl_usd_m, time_ms=event.ts_ms, direction=-1 if event.side == "long" else 1,
        )
        for event in hl.liq_events
        if event.ts_ms >= _MIN_PAST_MS
    ]  # fmt: skip


def _smart_move(event: SmartEvent) -> tuple[str, LadderDir]:
    """（叫法, 方向）：按推动价格的方向归类，平多、减多算空方，平空、减空算多方。"""
    held: LadderDir = 1 if event.side == "long" else -1
    exit_word = _EXIT_CN.get((event.action, event.side))
    if exit_word is None:
        return ("做多" if held == 1 else "做空"), held
    return exit_word, -1 if held == 1 else 1


def _hl_smart(hl: HlPositionsBlock) -> list[LadderItem]:
    def one(event: SmartEvent) -> LadderItem:
        tag = "画像中" if event.tag is None else TAG_CN[event.tag]
        priority = _HL_SMART_PRIORITY[event.tag] + (_WHALE_BONUS if event.is_whale else 0)
        word, direction = _smart_move(event)
        return _item(
            event.price, "hl_smart", f"{tag}{'鲸' if event.is_whale else ''}{word}",
            f"{ACTION_CN[event.action]} {event.delta_btc:g} BTC", priority,
            (
                ("地址", event.addr_short),
                ("标签", tag),
                ("变动", usd_amount(event.delta_usd_m)),
                ("规则版本", hl.profile_rule_version),
                ("口径", "实测 · 实验规则"),
            ),
            event.delta_usd_m, time_ms=event.ts_ms, direction=direction,
        )  # fmt: skip

    return [one(event) for event in hl.smart_events if event.ts_ms >= _MIN_PAST_MS]


def _swept_items(block: LiqEstBlock) -> list[LadderItem]:
    return [
        _item(
            row.px, "liq_est_swept", f"已扫{SIDE_CN[row.side]}估算带（模型）",
            f"{PROFILE_CN[row.profile]}，扫前相对强度 {row.rel:.0f}", _SWEPT_PRIORITY,
            (
                ("实际强平额",
                 "—" if row.actual_usd_m is None else f"≥ {usd_amount(row.actual_usd_m)}"),
                ("模型预计额", UNCALIBRATED),
                ("规则版本", block.rule_version),
            ),
            row.model_usd_m, time_ms=row.ts_ms, direction=-1 if row.side == "long" else 1,
        )
        for row in block.swept
    ]  # fmt: skip


def _batch_items(cex: CexPositionsBlock) -> list[LadderItem]:
    def one(venue: CexVenue, item: BatchItem) -> LadderItem:
        retained = "—" if item.retained_pct is None else f"{item.retained_pct:.0f}%"
        return _item(
            item.cost_mid, "cex_batch",
            f"{VENUE_CN[venue]}{SIDE_CN[item.side]}批次（估算）",
            f"不少于 {item.size_btc:,.0f} BTC，{item.status_label}",
            _BATCH_PRIORITY[item.confidence],
            (
                ("成本区", f"{usd(item.cost_lo)} – {usd(item.cost_hi)}"),
                ("留存", retained),
                ("状态", item.status_label),
                ("置信度", CONFIDENCE_CN[item.confidence]),
                ("规则版本", cex.rule_version),
            ),
            item.size_usd_m, time_ms=item.first_ms,
            direction=_BATCH_DIR[item.side],
        )  # fmt: skip

    return [
        one(venue.venue, item)
        for venue in cex.batches
        for item in venue.items
        if item.status != "cleared"
    ]


def build_chain_ladder_block() -> LadderBlock:
    """样例 chain_ladder 块 payload：七个类别都有条目；桶宽与 view_pct 同 ladder 样例。"""
    hl = build_hl_positions_block()
    cex = build_cex_positions_block()
    liq_est = build_liq_est_block()
    upcoming = _hl_liq_items(hl) + _hl_cost_items(hl) + _liq_est_items(liq_est)
    past = _hl_liq_past(hl) + _hl_smart(hl) + _swept_items(liq_est) + _batch_items(cex)
    return LadderBlock(
        price=cd.HL_MARK,
        bucket_usd=td.LADDER_BUCKET_USD,
        categories=tuple(
            LadderCategory.model_validate({"id": cat_id, "name": name, "side": side})
            for cat_id, name, side in CATEGORIES
        ),
        upcoming=tuple(sorted(upcoming, key=lambda i: (-i.price, -i.priority, i.cat, i.label))),
        past=tuple(sorted(past, key=lambda i: (-i.price, -(i.time_ms or 0), i.cat, i.label))),
        rule_version=cd.CHAIN_LADDER_VERSION,
    )
