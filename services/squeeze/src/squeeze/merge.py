"""双所合并与标签（规格 4.2，自定基线）。除日志外是纯函数。

同一 `sym` 在两所都上榜、换算到同一单位后价格又对得上时互为对手盘：两侧候选都标 `is_dual` 并带上
对方的分数与阶段，另出一行 `DualRow`。标签按优先级从高到低判定，取最高命中。

价差超过 `max_price_diff_pct` 的不配对、不给标签，写进 `unpaired`：可能是同名不同币，也可能是同一个
币在两所脱节（充提暂停时没人搬砖，各走各的价）。两种情形下「两所共振」都不成立，这里不去分辨。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from common.logging import get_logger
from contract import (
    CandidateBrief,
    CrossPrio,
    DualRow,
    DualRules,
    Exchange,
    SqueezeCandidate,
    SqueezeRules,
    UnpairedRow,
)
from squeeze.units import price_diff_pct

_log = get_logger(__name__)
_PRICE_DIGITS: Final = 4
_FUNDING_DIGITS: Final = 6  # 费率差先舍入再比较，避免 0.03 − 0.01 这类浮点误差落在阈值另一侧


@dataclass(frozen=True, slots=True)
class MergeResult:
    """合并结果。"""

    candidates: tuple[SqueezeCandidate, ...]
    """带双所字段的候选，按总分降序。"""
    dual: tuple[DualRow, ...]
    """按标签优先级降序。"""
    unpaired: tuple[UnpairedRow, ...] = ()
    """代号相同但价差过大、没有配对的，按价差从大到小。"""


def funding_diff_pct(binance: SqueezeCandidate, okx: SqueezeCandidate) -> float | None:
    """binance − okx 的单期费率差，百分点；任一侧缺失为 None。"""
    if binance.funding_pct is None or okx.funding_pct is None:
        return None
    return round(binance.funding_pct - okx.funding_pct, _FUNDING_DIGITS)


def cross_prio(a: SqueezeCandidate, b: SqueezeCandidate, rule: DualRules) -> CrossPrio:
    """两所候选的标签优先级（4 最高）；与参数顺序无关。"""
    if a.stage_code in rule.strong_stages and b.stage_code in rule.strong_stages:
        return 4
    if a.funding_pct is None or b.funding_pct is None:
        return 1
    if max(a.funding_pct, b.funding_pct) <= rule.neg_funding_lte_pct:
        return 3
    diff = abs(round(a.funding_pct - b.funding_pct, _FUNDING_DIGITS))
    return 2 if diff >= rule.funding_diff_gte_pct else 1


def _price_diff(a: SqueezeCandidate, b: SqueezeCandidate) -> float:
    """两所候选的价差，不舍入：配不配对按原值判定。与参数顺序无关。"""
    binance, okx = (a, b) if a.exchange == "binance" else (b, a)
    return price_diff_pct(
        binance.sym, binance=(binance.inst_id, binance.price), okx=(okx.inst_id, okx.price)
    )


def _too_far(diff_pct: float, rule: DualRules) -> bool:
    """价差大到不能当成同一个标的；恰好等于阈值仍算对得上。"""
    return rule.max_price_diff_pct is not None and abs(diff_pct) > rule.max_price_diff_pct


def _brief(c: SqueezeCandidate) -> CandidateBrief:
    return CandidateBrief(
        inst_id=c.inst_id,
        price=c.price,
        chg_24h_pct=c.chg_24h_pct,
        vol_24h_m=c.vol_24h_m,
        oi_m=c.oi_m,
        funding_pct=c.funding_pct,
        squeeze_score=c.squeeze_score,
        stage_code=c.stage_code,
        stage_label=c.stage_label,
        trade_url=c.trade_url,
    )


def _best_by_sym(
    candidates: Sequence[SqueezeCandidate], exchange: Exchange
) -> dict[str, SqueezeCandidate]:
    """每个 sym 在该所得分最高的候选（同所同币多个合约时用它配对）。"""
    best: dict[str, SqueezeCandidate] = {}
    for c in candidates:
        if c.exchange == exchange and (
            c.sym not in best or c.squeeze_score > best[c.sym].squeeze_score
        ):
            best[c.sym] = c
    return best


def _with_peer(
    c: SqueezeCandidate, peer: SqueezeCandidate, rules: SqueezeRules
) -> SqueezeCandidate:
    prio = cross_prio(c, peer, rules.dual)
    tag = next(t.tag for t in rules.dual.tags if t.prio == prio)
    return c.model_copy(
        update={
            "is_dual": True,
            "cross_tag": tag,
            "cross_prio": prio,
            "peer_score": peer.squeeze_score,
            "peer_stage": peer.stage_code,
        }
    )


def _dual_row(binance: SqueezeCandidate, okx: SqueezeCandidate, rules: SqueezeRules) -> DualRow:
    prio = cross_prio(binance, okx, rules.dual)
    return DualRow(
        sym=binance.sym,
        cross_tag=next(t.tag for t in rules.dual.tags if t.prio == prio),
        cross_prio=prio,
        binance=_brief(binance),
        okx=_brief(okx),
        funding_diff_pct=funding_diff_pct(binance, okx),
        price_diff_pct=round(_price_diff(binance, okx), _PRICE_DIGITS),
    )


def _unpaired_row(binance: SqueezeCandidate, okx: SqueezeCandidate, rule: DualRules) -> UnpairedRow:
    exact = _price_diff(binance, okx)
    shown = round(exact, _PRICE_DIGITS)
    limit = rule.max_price_diff_pct
    if limit is not None and abs(shown) < limit:  # 阈值的小数位比发布的还多时，舍入会掉到阈值以下
        shown = exact
    return UnpairedRow(
        sym=binance.sym, binance=_brief(binance), okx=_brief(okx), price_diff_pct=shown
    )


def _log_unpaired(rows: Sequence[UnpairedRow], rule: DualRules) -> None:
    """不是故障，页面上也列着；一个币停了充提能这样好几天，每轮都会记一条，所以只用 info。"""
    if not rows:
        return
    _log.info(
        "dual_price_mismatch",
        count=len(rows),
        max_price_diff_pct=rule.max_price_diff_pct,
        rows=[
            {
                "sym": row.sym,
                "price_diff_pct": row.price_diff_pct,
                "binance": f"{row.binance.inst_id}@{row.binance.price}",
                "okx": f"{row.okx.inst_id}@{row.okx.price}",
            }
            for row in rows
        ],
        decision="not_paired",
    )


def merge_dual(candidates: Sequence[SqueezeCandidate], rules: SqueezeRules) -> MergeResult:
    """给两所都上榜且价格对得上的标的打双所标签，并生成双所比对行；价格对不上的另外列出。"""
    best: dict[Exchange, dict[str, SqueezeCandidate]] = {
        "binance": _best_by_sym(candidates, "binance"),
        "okx": _best_by_sym(candidates, "okx"),
    }
    other: dict[Exchange, Exchange] = {"binance": "okx", "okx": "binance"}
    pairs = [
        (best["binance"][sym], best["okx"][sym])
        for sym in sorted(best["binance"].keys() & best["okx"].keys())
    ]
    apart = [(b, o) for b, o in pairs if _too_far(_price_diff(b, o), rules.dual)]
    apart_syms = {b.sym for b, _ in apart}

    def marked(c: SqueezeCandidate) -> SqueezeCandidate:
        peer = None if c.sym in apart_syms else best[other[c.exchange]].get(c.sym)
        # 同所同代号有好几个合约时，没被选去配对的那个也得自己对得上价。
        if peer is None or _too_far(_price_diff(c, peer), rules.dual):
            return c
        return _with_peer(c, peer, rules)

    dual = [_dual_row(b, o, rules) for b, o in pairs if b.sym not in apart_syms]
    unpaired = [_unpaired_row(b, o, rules.dual) for b, o in apart]
    unpaired.sort(key=lambda row: (-abs(row.price_diff_pct), row.sym))
    _log_unpaired(unpaired, rules.dual)
    return MergeResult(
        candidates=tuple(
            sorted(map(marked, candidates), key=lambda c: (-c.squeeze_score, c.sym, c.exchange))
        ),
        dual=tuple(sorted(dual, key=lambda d: (-d.cross_prio, d.sym))),
        unpaired=tuple(unpaired),
    )
