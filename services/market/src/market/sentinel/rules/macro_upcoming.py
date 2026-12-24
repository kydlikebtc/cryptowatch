"""规则 `macro_upcoming`：重要宏观事件公布前提醒（P5 规格 2.5）。"""

from __future__ import annotations

from typing import Final

from market.sentinel.rules._macro import (
    Release,
    doubt_reasons,
    group_releases,
    labels,
    schedule_label,
    table_checked_ms,
)
from market.sentinel.rules._shared import MINUTE_MS
from market.sentinel.types import Candidate, RuleCfg, Snapshot
from market.timetext import fmt_utc

__all__ = ["macro_upcoming"]

RULE_ID: Final = "macro_upcoming"


def _schedule_line(release: Release) -> str:
    doubt = doubt_reasons(release)
    if doubt is not None:
        return f"{doubt}，实际时刻可能不同"
    if (table_ms := table_checked_ms(release)) is not None:
        return f"日期取自官方年度日程（{fmt_utc(table_ms)} 对照），临时改期不会自动更新"
    checked_ms = min(event.verified_ms or 0 for event in release.high)
    return f"日程已与官方核对（{fmt_utc(checked_ms)}）"


def _key(release: Release) -> str:
    """时刻 + 事件种类：改期、同一分钟又加进别的事件，都算一次新的提醒；中途核对上了不算。"""
    kinds = "+".join(sorted({event.kind for event in release.high}))
    return f"{RULE_ID}:{release.ts_ms}:{kinds}"


def _candidate(release: Release, snapshot: Snapshot, rule_cfg: RuleCfg) -> Candidate:
    left_min = -(-(release.ts_ms - snapshot.ts_ms) // MINUTE_MS)
    titles = "、".join(event.title for event in release.high)
    others = labels(release.others).strip()
    when = fmt_utc(release.ts_ms)
    return Candidate(
        rule_id=RULE_ID,
        dir=0,
        severity=rule_cfg.severity,
        title=f"{labels(release.high)}约 {left_min} 分钟后公布",
        lines=(
            f"{titles}，预定 {when} 公布" + (f"；同一时刻还有 {others}" if others else ""),
            _schedule_line(release),
            "只有日程，没有预期值与实际值；留意公布前后的波动",
        ),
        kv=(
            ("公布时刻", when),
            ("剩余", f"约 {left_min} 分钟"),
            ("日程", schedule_label(release)),
            ("来源", "、".join(dict.fromkeys(event.source for event in release.high))),
            *((("同时公布", others),) if others else ()),
        ),
        dedup_key=_key(release),
        price=snapshot.price,
    )


def macro_upcoming(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """高重要度事件公布前 `lead_min` 分钟内（含）、尚未到点时提醒，每次公布一条。

    不依赖上一轮快照：进程在公布前不久才启动也会补上，文案写实际还剩的分钟数。到点之后不再报。
    同一分钟的几个事件并成一条（见 `_macro`）。从未对照过官方原文或仍是暂定的，写明「日程未校验」；
    只按年度日程表、没有在线核对的，写明来源与对照时刻。
    dedup_key：`macro_upcoming:{公布时刻}:{事件种类}`。
    """
    if snapshot.macro is None:
        return []
    lead_ms = rule_cfg.param("lead_min") * MINUTE_MS
    return [
        _candidate(release, snapshot, rule_cfg)
        for release in group_releases(snapshot.macro.events)
        if 0 < release.ts_ms - snapshot.ts_ms <= lead_ms
    ]
