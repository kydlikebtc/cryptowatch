"""组装一条链上哨兵样例事件。"""

from __future__ import annotations

from typing import Final

from contract.ladder import LadderDir
from contract.samples import chain_data as cd
from contract.samples.data import GENERATED_MS
from contract.samples.sentinels_data import HOUR_MS, context_of
from contract.sentinels import SentinelCat, SentinelEvent, Severity, sentinel_event_id

__all__ = ["chain_event"]


_CONTEXT_SINCE_H: Final = 13.4
"""更早的事件当时没有取到行情侧的上下文句，写 null（页面要能显示这种情形）。"""


def _context(ts_ms: int, price: float | None) -> str | None:
    """触发时行情侧的上下文句，写法与行情哨兵样例相同。"""
    ago_h = (GENERATED_MS - ts_ms) / HOUR_MS
    return None if price is None or ago_h > _CONTEXT_SINCE_H else context_of(ago_h, price)


def chain_event(
    ts_ms: int,
    cat: SentinelCat,
    rule_id: str,
    direction: LadderDir,
    severity: Severity,
    price: float | None,
    title: str,
    lines: tuple[str, ...],
    kv: tuple[tuple[str, str], ...],
    key: str,
) -> SentinelEvent:
    """`key` 是去重键里规则名之后的部分。"""
    dedup_key = f"{rule_id}:{key}"
    return SentinelEvent(
        id=sentinel_event_id(dedup_key, ts_ms),
        ts_ms=ts_ms,
        cat=cat,
        rule_id=rule_id,
        rule_version=cd.CHAIN_SENTINEL_VERSION,
        dir=direction,
        severity=severity,
        price=price,
        title=title,
        lines=lines,
        context=_context(ts_ms, price),
        kv=kv,
        dedup_key=dedup_key,
    )
