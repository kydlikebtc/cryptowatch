"""P2 样例：sentinels 块。文案、明细与上下文行照市场服务的规则逐字写，由
`services/market/tests/sentinel/test_contract_samples.py` 对拍。
"""

from __future__ import annotations

from typing import Final

from contract.samples import structure_data as sd
from contract.samples.sentinels_data import seed_event
from contract.samples.sentinels_flow import flow_seeds
from contract.samples.sentinels_structure import structure_seeds
from contract.samples.structure_sample import ago_ms
from contract.sentinels import (
    SENTINEL_CATS,
    CatCount,
    SentinelCat,
    SentinelEvent,
    SentinelsBlock,
    is_important,
)

_DAY_H: Final = 24.0
CAT_NAMES: Final[dict[SentinelCat, str]] = {
    "structure": "结构",
    "market": "行情",
    "derivatives": "衍生品",
    "positioning": "持仓",
    "options": "期权",
    "system": "系统",
}


def usd(value: float) -> str:
    """价格的统一写法：千分位、不带小数（有小数时保留 1 位）。"""
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.1f}"


def build_sentinel_events() -> tuple[SentinelEvent, ...]:
    """全部样例事件，按 ts_ms 降序、同刻按 id 升序。"""
    seeds = (*structure_seeds(), *flow_seeds())
    return tuple(sorted((seed_event(seed) for seed in seeds), key=lambda e: (-e.ts_ms, e.id)))


def important_since(events: tuple[SentinelEvent, ...], since_ms: int) -> tuple[SentinelEvent, ...]:
    """`since_ms` 以来的重要事件，保持原有顺序（样例远少于上限，不涉及取舍）。"""
    return tuple(e for e in events if e.ts_ms >= since_ms and is_important(e))


def build_sentinels_block() -> SentinelsBlock:
    """样例 sentinels 块 payload：14 条事件，覆盖 5 个类别、三档严重度与两组规则版本。"""
    events = build_sentinel_events()
    since_ms = ago_ms(_DAY_H)
    important = important_since(events, since_ms)
    return SentinelsBlock(
        events=events,
        counts_24h=tuple(
            CatCount(
                cat=cat,
                name=CAT_NAMES[cat],
                n=sum(1 for e in events if e.cat == cat and e.ts_ms >= since_ms),
            )
            for cat in SENTINEL_CATS
        ),
        rule_version=sd.SENTINEL_RULE_VERSION,
        important=important,
        important_n_24h=len(important),
    )
