"""规则 `cvd_divergence`：出现新的 CVD 背离（P2 规格 4.3，对应 3.5）。"""

from __future__ import annotations

from typing import Final

from market.domain_p2 import Divergence, DivergenceVerdict
from market.sentinel.rules._divergences import FRAME, div_kv, known_divergences, volume_text
from market.sentinel.rules._shared import fmt_qty
from market.sentinel.texts import DIVERGENCE_LABELS, fmt_usd
from market.sentinel.types import Candidate, RuleCfg, Snapshot

__all__ = ["cvd_divergence"]

RULE_ID = "cvd_divergence"
_FOLLOW_UP: Final[dict[DivergenceVerdict, str]] = {
    "tentative": "缩量，先按假信号对待",
    "pending": "等待放量的顺向 K 线确认",
    "confirmed": "已获放量的顺向 K 线确认",
}
"""出现时各判定的后续写法；expired 不在内（已失效的背离不再报出现）。"""


def _price_line(div: Divergence, symbol: str) -> str:
    """价格创新高（新低）而 CVD 没有跟上的那一句。"""
    second, first = fmt_qty(div.second_cvd, symbol), fmt_qty(div.first_cvd, symbol)
    if div.kind == "bearish":
        return (
            f"价格创新高 {fmt_usd(div.second_px)}（前高 {fmt_usd(div.first_px)}），"
            f"累计主动净量 {second} 未超过前高处的 {first}"
        )
    return (
        f"价格创新低 {fmt_usd(div.second_px)}（前低 {fmt_usd(div.first_px)}），"
        f"累计主动净量 {second} 未低于前低处的 {first}"
    )


def _candidate(div: Divergence, follow_up: str, snapshot: Snapshot, rule_cfg: RuleCfg) -> Candidate:
    return Candidate(
        rule_id=RULE_ID,
        dir=div.dir,
        severity=rule_cfg.severity,
        title=f"{FRAME} 出现{DIVERGENCE_LABELS[div.kind]}",
        lines=(
            _price_line(div, snapshot.symbol),
            f"新极值那根量能为同周期均量的 {volume_text(div)}；{follow_up}",
        ),
        kv=div_kv(div, snapshot.symbol),
        dedup_key=f"{RULE_ID}:{div.key}",
        price=snapshot.price,
    )


def cvd_divergence(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """CVD 背离出现：`snapshot.divergences` 里出现上一轮没有的 `Divergence.key`。

    没有上一轮、或上一轮不具备结构数据时不出。首次见到时已确认的照报（确认另由
    `divergence_confirmed` 报）；首次见到时已失效的不报。
    tentative 时在要点行注明「缩量，先按假信号对待」。dir 取背离方向（看跌 -1、看涨 1）。
    dedup_key：`cvd_divergence:{div.key}`。
    """
    known = known_divergences(prev_snapshot)
    if known is None:
        return []
    found: list[Candidate] = []
    for div in snapshot.divergences:
        follow_up = _FOLLOW_UP.get(div.verdict)
        if div.key not in known and follow_up is not None:
            found.append(_candidate(div, follow_up, snapshot, rule_cfg))
    return found
