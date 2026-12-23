"""双所合并与标签（规格 4.2，自定基线）。纯函数。

同一 `sym` 在两所都入围时互为对手盘：两侧候选都标 `is_dual` 并带上对方的分数与阶段，
另出一行 `DualRow`。标签按优先级从高到低判定，取最高命中。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from contract import (
    CandidateBrief,
    CrossPrio,
    DualRow,
    DualRules,
    Exchange,
    SqueezeCandidate,
    SqueezeRules,
)

_FUNDING_DIGITS: Final = 6  # 费率差先舍入再比较，避免 0.03 − 0.01 这类浮点误差落在阈值另一侧


@dataclass(frozen=True, slots=True)
class MergeResult:
    """合并结果：带双所字段的候选（按总分降序）与双所行（按优先级降序）。"""

    candidates: tuple[SqueezeCandidate, ...]
    dual: tuple[DualRow, ...]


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
    )


def merge_dual(candidates: Sequence[SqueezeCandidate], rules: SqueezeRules) -> MergeResult:
    """给两所都入围的标的打双所标签，并生成双所比对行。"""
    best: dict[Exchange, dict[str, SqueezeCandidate]] = {
        "binance": _best_by_sym(candidates, "binance"),
        "okx": _best_by_sym(candidates, "okx"),
    }
    other: dict[Exchange, Exchange] = {"binance": "okx", "okx": "binance"}
    merged = [
        _with_peer(c, peer, rules) if (peer := best[other[c.exchange]].get(c.sym)) else c
        for c in candidates
    ]
    shared = sorted(best["binance"].keys() & best["okx"].keys())
    rows = [_dual_row(best["binance"][sym], best["okx"][sym], rules) for sym in shared]
    return MergeResult(
        candidates=tuple(sorted(merged, key=lambda c: (-c.squeeze_score, c.sym, c.exchange))),
        dual=tuple(sorted(rows, key=lambda d: (-d.cross_prio, d.sym))),
    )
