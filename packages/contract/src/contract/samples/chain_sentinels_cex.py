"""chain_sentinels 样例里的 CEX 事件：估算批次的出现与变化、大额主动成交。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final, Literal

from contract.cex_positions import BatchItem, BatchStatus, CexPositionsBlock
from contract.chain_base import CEX_VENUES, CexVenue
from contract.ladder import LadderDir
from contract.samples import chain_data as cd
from contract.samples import terminal_data as td
from contract.samples.cex_sample import build_cex_positions_block
from contract.samples.chain_ladder_sample import CONFIDENCE_CN, SIDE_CN, VENUE_CN
from contract.samples.chain_path import bar_at, typical
from contract.samples.chain_sentinel_event import chain_event
from contract.samples.data import GENERATED_MS
from contract.samples.sentinel_texts import (
    fmt_m,
    fmt_share,
    fmt_size,
    fmt_span,
    fmt_usd,
    fmt_utc,
    fmt_utc_span,
)
from contract.sentinels import SentinelEvent

Kv = tuple[tuple[str, str], ...]
TakerSide = Literal["buy", "sell"]
_MINUTE_MS: Final = 60_000
_HOUR_MS: Final = 3_600_000
_CLEARED_CN: Final = {"stop": "止损", "profit": "止盈", "flat": "平出"}
_READINGS: Final[dict[BatchStatus, str]] = {
    "stopping_out": "1H 收盘在成本区不利一侧，最近几小时被明显冲减",
    "cleared": "剩余已经很少",
}
"""样例里会报的两种目标状态，以及各自的含义。"""
_BEFORE: Final[dict[BatchStatus, BatchStatus]] = {
    "stopping_out": "underwater_reducing",
    "cleared": "in_profit_reduced",
}
"""变化之前的状态。"""

TAKER_WINDOW_MIN: Final = 15
_TAKER_TIER: Final = "最高档"
_TAKER_CN: Final[dict[TakerSide, str]] = {"buy": "买入", "sell": "卖出"}
_TAKER_SPLIT: Final[tuple[tuple[CexVenue, float, int], ...]] = (
    ("binance", 0.5, 0), ("bybit", 0.3, 0), ("okx", 0.2, -1),
)  # fmt: skip
"""一个方向的合计怎么拆到各所：（场所，占比，相对现价桶偏移几桶）。"""
_TAKER_MEAN_ORDER_M: Final = 1.3
_BIN_USD: Final = 50.0
# 大单窗口：(窗口起点距生成时刻几个 15 分钟, 主动买合计, 主动卖合计)，百万美元；None = 没有成交。
TAKER_WINDOWS: Final[tuple[tuple[int, float | None, float | None], ...]] = (
    (9, 6.1, 5.3), (13, 7.4, 5.8), (17, 5.2, 6.6), (21, 9.8, None), (25, 5.5, 7.1),
    (29, 8.3, 6.0), (33, 6.7, 5.1), (37, 5.9, 9.2), (41, 7.0, 6.4), (45, 5.4, 5.6),
    (49, 6.2, 8.8), (53, 5.7, 11.5), (54, 6.9, 14.2), (55, 8.1, 19.7),
)  # fmt: skip


# ---------------------------------------------------------------- 估算批次
def _priced(item: BatchItem, price: float) -> dict[str, float]:
    direction = 1 if item.side == "long" else -1
    return {"pnl_pct": round(direction * (price / item.cost_mid - 1) * 100, 2)}


def batch_at_birth(item: BatchItem, price: float) -> BatchItem:
    """批次刚出现时的样子：还没有被冲减。跨两小时的批次也直接用合并后的规模，不另编第一小时的数。"""
    return item.model_copy(
        update={
            **_priced(item, price),
            "retained_pct": 100.0,
            "status": "fresh",
            "status_label": cd.BATCH_STATUS_LABELS["fresh"],
            "status_since_ms": item.first_ms + _HOUR_MS,
            "cleared_reason": None,
        }
    )


def batch_before(item: BatchItem) -> BatchItem | None:
    """批次进入当前状态之前的样子；样例不为它的当前状态出事件时为 None。"""
    status = _BEFORE.get(item.status)
    if status is None or item.side == "unknown":
        return None
    label = cd.BATCH_STATUS_LABELS[status]
    return item.model_copy(update={"status": status, "status_label": label, "cleared_reason": None})


def price_at(ts_ms: int) -> float:
    """样例行情里 `ts_ms` 所在那一分钟的典型价。"""
    return typical(bar_at((GENERATED_MS - ts_ms) // _MINUTE_MS))


def _yes_no(value: bool | None) -> str:
    return "—" if value is None else "是" if value else "否"


def _batch_kv(venue: CexVenue, item: BatchItem) -> Kv:
    return (
        ("场所", VENUE_CN[venue]),
        ("方向", SIDE_CN[item.side]),
        ("首小时", fmt_utc(item.first_ms)),
        ("规模", f"不少于 {fmt_size(item.size_btc, td.SYMBOL)}（{fmt_m(item.size_usd_m)}）"),
        ("成本区", fmt_span(item.cost_lo, item.cost_hi)),
        ("留存", fmt_share(item.retained_pct)),
        ("相对成本", "—" if item.pnl_pct is None else f"{item.pnl_pct:+.2f}%"),
        ("方向置信度", CONFIDENCE_CN[item.confidence]),
        ("跨所同向", _yes_no(item.cross_venue)),
        ("HL 成本带重叠", _yes_no(item.hl_resonance)),
        ("口径", "估算，由 OI 增量与主动量推算"),
    )


def _venue_lead(venue: CexVenue) -> str:
    """放在中文前面的场所名：西文名后留一个空格。"""
    name = VENUE_CN[venue]
    return f"{name} " if name.isascii() else name


def _batch_new(venue: CexVenue, item: BatchItem) -> SentinelEvent:
    ts_ms = item.first_ms + _HOUR_MS
    price = price_at(ts_ms)
    born = batch_at_birth(item, price)
    direction: LadderDir = 1 if item.side == "long" else -1
    size = f"{fmt_size(born.size_btc, td.SYMBOL)}（{fmt_m(born.size_usd_m)}）"
    return chain_event(
        ts_ms, "positioning", "cex_batch_new", direction, "info", price,
        f"{_venue_lead(venue)}出现新的{SIDE_CN[item.side]}批次（估算）",
        (
            f"规模不少于 {size}，取自该小时的 OI 净增，已达显著门槛",
            f"估算成本区 {fmt_span(born.cost_lo, born.cost_hi)}，中值 {fmt_usd(born.cost_mid)}；"
            f"方向置信度{CONFIDENCE_CN[born.confidence]}",
            "方向指主动方，由 OI 增量与主动量推算，不是逐户持仓",
        ),
        _batch_kv(venue, born),
        item.id,
    )  # fmt: skip


def _batch_state(venue: CexVenue, item: BatchItem, before: BatchItem) -> SentinelEvent:
    ts_ms, label = item.status_since_ms, item.status_label
    price = price_at(ts_ms)
    then = item.model_copy(update=_priced(item, price))
    reason = item.cleared_reason
    reading = _READINGS[item.status]
    return chain_event(
        ts_ms, "positioning", "cex_batch_state", -1 if item.side == "long" else 1, "warn", price,
        f"{_venue_lead(venue)}{SIDE_CN[item.side]}批次：{label}（估算）",
        (
            f"状态由「{before.status_label}」变为「{label}」，自 {fmt_utc(ts_ms)} 起",
            reading if reason is None else f"{reading}，冲减以{_CLEARED_CN[reason]}为主",
            f"留存 {fmt_share(item.retained_pct)}，"
            f"估算成本区 {fmt_span(item.cost_lo, item.cost_hi)}；不是逐户持仓",
        ),
        (("状态", label), ("上一状态", before.status_label), *_batch_kv(venue, then)),
        f"{item.id}:{item.status}",
    )  # fmt: skip


def batch_events(block: CexPositionsBlock | None = None) -> list[SentinelEvent]:
    """每个方向明确的批次一条「出现」；停在疑似止损、已出清的再加一条「变化」。"""
    rows: list[SentinelEvent] = []
    for group in (block or build_cex_positions_block()).batches:
        for item in group.items:
            if item.side == "unknown":
                continue
            rows.append(_batch_new(group.venue, item))
            before = batch_before(item)
            if before is not None:
                rows.append(_batch_state(group.venue, item, before))
    return rows


# ---------------------------------------------------------------- 大额主动成交
@dataclass(frozen=True, slots=True)
class TakerCell:
    """一个场所在一个价格桶里、某方向的大额主动成交；字段含义同链上服务的存储单元。"""

    venue: CexVenue
    side: TakerSide
    open_ms: int
    price_bin: float
    base: float
    n: int


def taker_start_ms(quarters_ago: int) -> int:
    """距生成时刻 `quarters_ago` 个 15 分钟的窗口起点。"""
    return cd.ago_min_ms(quarters_ago * TAKER_WINDOW_MIN)


def _side_cells(quarters_ago: int, side: TakerSide, usd_m: float | None) -> tuple[TakerCell, ...]:
    if usd_m is None:
        return ()
    last_min = (quarters_ago - 1) * TAKER_WINDOW_MIN + 1
    bin_px = typical(bar_at(last_min)) // _BIN_USD * _BIN_USD
    return tuple(
        TakerCell(
            venue=venue,
            side=side,
            open_ms=cd.ago_min_ms(last_min),
            price_bin=bin_px + shift * _BIN_USD,
            base=round(usd_m * share * 1e6 / (bin_px + shift * _BIN_USD), 3),
            n=max(1, math.floor(usd_m * share / _TAKER_MEAN_ORDER_M)),
        )
        for venue, share, shift in _TAKER_SPLIT
    )


def taker_cells(quarters_ago: int) -> tuple[TakerCell, ...]:
    """一个窗口里的全部单元，先买后卖。"""
    _, buy, sell = next(row for row in TAKER_WINDOWS if row[0] == quarters_ago)
    return _side_cells(quarters_ago, "buy", buy) + _side_cells(quarters_ago, "sell", sell)


def _usd_m(cells: tuple[TakerCell, ...]) -> float:
    return math.fsum(cell.base * cell.price_bin for cell in cells) / 1e6


def _opposite_line(other: tuple[TakerCell, ...], word: str) -> str:
    if not other:
        return f"同窗口没有同档的主动{word}"
    size = fmt_size(math.fsum(cell.base for cell in other), td.SYMBOL)
    count = sum(cell.n for cell in other)
    return f"同窗口主动{word}合计 {size}（约 {fmt_m(_usd_m(other))}），{count} 笔"


def _busiest(cells: tuple[TakerCell, ...]) -> tuple[float, float]:
    """成交最集中的价格桶与它的数量，跨场所合计。"""
    totals = {
        px: math.fsum(cell.base for cell in cells if cell.price_bin == px)
        for px in {cell.price_bin for cell in cells}
    }
    price = max(totals, key=lambda px: (totals[px], px))
    return price, totals[price]


def _taker_event(quarters_ago: int, side: TakerSide) -> SentinelEvent:
    """一个 15 分钟窗口里某方向的合计；窗口收完、下一分钟的那一轮出事件。"""
    cells = taker_cells(quarters_ago)
    own = tuple(cell for cell in cells if cell.side == side)
    other = tuple(cell for cell in cells if cell.side != side)
    start_ms = taker_start_ms(quarters_ago)
    end_ms = start_ms + TAKER_WINDOW_MIN * _MINUTE_MS
    word, other_word = _TAKER_CN[side], _TAKER_CN["sell" if side == "buy" else "buy"]
    base, usd = math.fsum(cell.base for cell in own), fmt_m(_usd_m(own))
    size, count = fmt_size(base, td.SYMBOL), sum(cell.n for cell in own)
    venues = "、".join(VENUE_CN[v] for v in CEX_VENUES if v in {cell.venue for cell in own})
    top_px, top_base = _busiest(own)
    ts_min = (quarters_ago - 1) * TAKER_WINDOW_MIN - 1
    return chain_event(
        cd.event_ms(ts_min), "market", "big_taker_trade", 1 if side == "buy" else -1, "info",
        typical(bar_at(ts_min)), f"近 {TAKER_WINDOW_MIN} 分钟大额主动{word}合计 {usd}",
        (
            f"{_TAKER_TIER}母单主动{word}合计 {size}（约 {usd}），共 {count} 笔，来自{venues}",
            f"最集中的价位：{fmt_usd(top_px)} 一带，{fmt_size(top_base, td.SYMBOL)}",
            _opposite_line(other, other_word),
            "拆单与冰山单识别不出来，做市对冲单会被计入",
        ),
        (
            ("场所", venues),
            ("方向", f"主动{word}"),
            ("窗口", fmt_utc_span(start_ms, end_ms)),
            ("合计", usd),
            ("数量", size),
            ("笔数", f"{count} 笔"),
            ("最集中价位", f"{fmt_usd(top_px)}（占 {fmt_share(top_base / base * 100)}）"),
            ("反方向合计", fmt_m(_usd_m(other))),
            ("档位", _TAKER_TIER),
            ("口径", "公开成交流，按母单分档"),
        ),
        f"{side}:{start_ms}",
    )  # fmt: skip


def taker_events() -> list[SentinelEvent]:
    """全部大单窗口；有成交的方向各一条。"""
    sides: tuple[TakerSide, ...] = ("buy", "sell")
    return [
        _taker_event(ago, side)
        for ago, buy, sell in TAKER_WINDOWS
        for side, amount in zip(sides, (buy, sell), strict=True)
        if amount is not None
    ]
