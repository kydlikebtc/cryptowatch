"""规则 `big_taker_trade`：刚收完的 15 分钟里最高档大额主动成交的合计（P5 规格第 3 节）。

分档见 P3 规格第 8 节。逐笔提示看不出谁占上风，还会占满每小时的事件名额，所以按窗口、分方向合计。
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Final

from chain.domain import BigTradeCell, TakerSide
from chain.sentinel.snapshot import BigTradeWindow, ChainSnapshot
from chain.sentinel.texts import VENUE_LABELS, fmt_m, fmt_price, fmt_share, fmt_size, fmt_utc_span
from contract import CEX_VENUES
from sentinelkit import Candidate, RuleCfg

__all__ = ["TakerTotal", "big_taker_trade", "received_minutes", "taker_total"]

RULE_ID = "big_taker_trade"
_TOP_TIER: Final = 3
_USD_PER_M: Final = 1_000_000.0
_MINUTE_MS: Final = 60_000
_OUTAGE_MIN: Final = 3
"""连续多少分钟三所都没有任何一档的成交才算断流。BTC 上实测约 30 小时：连着时三所合计几乎每分钟
都有，只见过孤立的一分钟空档；再长的都对应断线或重启。"""
_WORDS: Final[dict[TakerSide, str]] = {"buy": "买入", "sell": "卖出"}


@dataclass(frozen=True, slots=True)
class TakerTotal:
    """一个窗口里某方向的合计；没有成交时全为 0。

    Attributes:
        usd: 按价格桶下沿折算，略微偏小，文案写「约」。
        n_min, n_max: 母单笔数。单元只记总笔数，买卖都有的单元分不出各占几笔，只给得出上下限。
    """

    base: float
    usd: float
    n_min: int
    n_max: int


def _amount(item: BigTradeCell, side: TakerSide) -> float:
    return item.buy_base if side == "buy" else item.sell_base


def _on_side(cells: Sequence[BigTradeCell], side: TakerSide) -> list[BigTradeCell]:
    return [item for item in cells if _amount(item, side) > 0]


def _is_mixed(item: BigTradeCell) -> bool:
    return item.buy_base > 0 and item.sell_base > 0


def taker_total(cells: Sequence[BigTradeCell], side: TakerSide) -> TakerTotal:
    """`cells` 里主动买（或卖）的合计；档位由调用方先筛好。"""
    own = _on_side(cells, side)
    return TakerTotal(
        base=math.fsum(_amount(item, side) for item in own),
        usd=math.fsum(_amount(item, side) * item.price_bin for item in own),
        n_min=sum(1 if _is_mixed(item) else item.n for item in own),
        n_max=sum(item.n - 1 if _is_mixed(item) else item.n for item in own),
    )


def received_minutes(window: BigTradeWindow) -> int:
    """窗口里约有几分钟收到了成交：扣掉连续 `_OUTAGE_MIN` 分钟以上三所都没有记录的空档。

    `window.cells` 含全部档位才看得出来。只断了一两所时看不出，那一段仍算收到。
    """
    seen = {(item.open_ms - window.start_ms) // _MINUTE_MS for item in window.cells}
    total = (window.end_ms - window.start_ms) // _MINUTE_MS
    edges = sorted({-1, total} | {minute for minute in seen if 0 <= minute < total})
    gaps = (after - before - 1 for before, after in pairwise(edges))
    return total - sum(gap for gap in gaps if gap >= _OUTAGE_MIN)


def _count_text(total: TakerTotal) -> str:
    """母单笔数；分不清时写成范围。例：3 笔、3–6 笔。"""
    if total.n_min == total.n_max:
        return f"{total.n_min} 笔"
    return f"{total.n_min}–{total.n_max} 笔"


def _busiest_price(cells: Sequence[BigTradeCell], side: TakerSide) -> tuple[float, float]:
    """成交最集中的价格桶与它的数量：同一价位跨场所、跨分钟合计；一样多时取较高的价位。"""
    by_price: dict[float, float] = defaultdict(float)
    for item in _on_side(cells, side):
        by_price[item.price_bin] += _amount(item, side)
    price, base = max(by_price.items(), key=lambda pair: (pair[1], pair[0]))
    return price, base


def _current_price(snapshot: ChainSnapshot, fallback: float) -> float:
    """事件的现价：HL 标记价最新，其次 CEX 块的价格，都没有就用成交最集中的价格桶。"""
    for block in (snapshot.hl, snapshot.cex):
        if block is not None and block.price is not None:
            return block.price
    return fallback


def _opposite_line(other: TakerTotal, side: TakerSide, symbol: str) -> str:
    word = _WORDS["sell" if side == "buy" else "buy"]
    if other.n_min == 0:
        return f"同窗口没有同档的主动{word}"
    size = f"{fmt_size(other.base, symbol)}（约 {fmt_m(other.usd / _USD_PER_M)}）"
    return f"同窗口主动{word}合计 {size}，{_count_text(other)}"


def _candidate(
    side: TakerSide,
    window: BigTradeWindow,
    cells: Sequence[BigTradeCell],
    snapshot: ChainSnapshot,
    rule_cfg: RuleCfg,
) -> Candidate:
    word, symbol = _WORDS[side], cells[0].symbol
    total, other = taker_total(cells, side), taker_total(cells, "sell" if side == "buy" else "buy")
    present = {item.venue for item in _on_side(cells, side)}
    venues = "、".join(VENUE_LABELS[venue] for venue in CEX_VENUES if venue in present)
    price, at_price = _busiest_price(cells, side)
    min_tier = int(rule_cfg.param("min_tier"))
    tier = "最高档" if min_tier >= _TOP_TIER else f"第 {min_tier} 档及以上"
    size, usd = fmt_size(total.base, symbol), fmt_m(total.usd / _USD_PER_M)
    minutes, received = (window.end_ms - window.start_ms) // _MINUTE_MS, received_minutes(window)
    partial = f"这 {minutes} 分钟里只收到约 {received} 分钟的成交，合计只会偏小"
    return Candidate(
        rule_id=RULE_ID,
        dir=1 if side == "buy" else -1,
        severity=rule_cfg.severity,
        title=f"近 {minutes} 分钟大额主动{word}合计 {usd}",
        lines=(
            f"{tier}母单主动{word}合计 {size}（约 {usd}），共 {_count_text(total)}，来自{venues}",
            f"最集中的价位：{fmt_price(price)} 一带，{fmt_size(at_price, symbol)}",
            _opposite_line(other, side, symbol),
            *(() if received == minutes else (partial,)),
            "拆单与冰山单识别不出来，做市对冲单会被计入",
        ),
        kv=(
            ("场所", venues),
            ("方向", f"主动{word}"),
            ("窗口", fmt_utc_span(window.start_ms, window.end_ms)),
            ("合计", usd),
            ("数量", size),
            ("笔数", _count_text(total)),
            ("最集中价位", f"{fmt_price(price)}（占 {fmt_share(at_price / total.base * 100)}）"),
            ("反方向合计", fmt_m(other.usd / _USD_PER_M)),
            ("档位", tier),
            ("口径", "公开成交流，按母单分档"),
        ),
        dedup_key=f"{RULE_ID}:{side}:{window.start_ms}",
        price=_current_price(snapshot, price),
    )


def big_taker_trade(
    snapshot: ChainSnapshot, prev_snapshot: ChainSnapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """窗口里档位 ≥ `min_tier` 的主动成交，某方向合计 ≥ `min_usd` 时出一条；每方向每窗口至多一条。

    水位型：窗口在下一个收完之前每一轮都在快照里，由引擎按键去重。所以重启后不重复；首次求值时
    合计还不够、稍后被晚到的单元补够的，也照样会出。已经出过的不改写，金额可能略小于最终合计。

    dir：主动买入 1，主动卖出 -1。dedup_key：`big_taker_trade:{buy|sell}:{窗口起点}`。
    """
    window = snapshot.big_trades_window
    cells = [item for item in window.cells if item.tier >= rule_cfg.param("min_tier")]
    return [
        _candidate(side, window, cells, snapshot, rule_cfg)
        for side in _WORDS
        if taker_total(cells, side).usd >= rule_cfg.param("min_usd")
    ]
