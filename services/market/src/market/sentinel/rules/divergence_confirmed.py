"""规则 `divergence_confirmed`：CVD 背离改判为已确认或已失效（P2 规格 4.3，对应 3.5）。"""

from __future__ import annotations

from typing import Final

from contract import Severity
from market.domain_p2 import Divergence, DivergenceVerdict
from market.sentinel.rules._divergences import FRAME, div_kv, known_divergences
from market.sentinel.rules._shared import HOUR_MS, fmt_elapsed
from market.sentinel.texts import DIVERGENCE_LABELS, VERDICT_LABELS, fmt_usd
from market.sentinel.types import Candidate, RuleCfg, Snapshot

__all__ = ["divergence_confirmed"]

RULE_ID = "divergence_confirmed"
_UNJUDGED: Final[frozenset[DivergenceVerdict]] = frozenset({"tentative", "pending"})
_EXPIRED_SEVERITY: Final[Severity] = "info"
"""失效只是撤回此前的提示，固定 info（规格口径）。"""
_FIRST_SEEN: Final = "首次出现"


def _is_judgement(div: Divergence, before: Divergence | None) -> bool:
    """这一轮是否发生了「未判定 → 已确认 / 已失效」。

    上一轮还没有这次背离的：已确认按改判算（与 `cvd_divergence` 同轮各出一条）；
    已失效不算——从没报过出现，也就不必报失效。
    """
    if div.verdict in _UNJUDGED:
        return False
    if before is None:
        return div.verdict == "confirmed"
    return before.verdict in _UNJUDGED


def _lines(div: Divergence) -> tuple[str, ...]:
    if div.verdict == "confirmed":
        waited = fmt_elapsed((div.verdict_ms - div.detected_ms) / HOUR_MS)
        return (
            f"出现 {waited}后获放量的顺向 K 线确认，判定改为「{VERDICT_LABELS['confirmed']}」",
            f"背离的新极值在 {fmt_usd(div.second_px)}，关注价格在该位置附近的反应",
        )
    return (
        f"确认期内没有出现放量的顺向 K 线，判定改为「{VERDICT_LABELS['expired']}」",
        "此前的背离提示不再跟踪",
    )


def _candidate(
    div: Divergence, before: Divergence | None, snapshot: Snapshot, rule_cfg: RuleCfg
) -> Candidate:
    confirmed = div.verdict == "confirmed"
    was = _FIRST_SEEN if before is None else VERDICT_LABELS[before.verdict]
    return Candidate(
        rule_id=RULE_ID,
        dir=div.dir if confirmed else 0,
        severity=rule_cfg.severity if confirmed else _EXPIRED_SEVERITY,
        title=f"{FRAME} {DIVERGENCE_LABELS[div.kind]}{VERDICT_LABELS[div.verdict]}",
        lines=_lines(div),
        kv=(*div_kv(div, snapshot.symbol), ("上一判定", was)),
        dedup_key=f"{RULE_ID}:{div.key}:{div.verdict}",
        price=snapshot.price,
    )


def divergence_confirmed(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """背离改判：同一 `Divergence.key` 的 `verdict` 由 tentative / pending 变为 confirmed 或 expired
    （expired 用 info、dir = 0；confirmed 用规则严重度、dir 取背离方向）。

    没有上一轮、或上一轮不具备结构数据时不出。上一轮还没有这次背离的：已确认照报，已失效不报。
    dedup_key：`divergence_confirmed:{div.key}:{verdict}`。
    """
    known = known_divergences(prev_snapshot)
    if known is None:
        return []
    return [
        _candidate(div, known.get(div.key), snapshot, rule_cfg)
        for div in snapshot.divergences
        if _is_judgement(div, known.get(div.key))
    ]
