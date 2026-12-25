"""规则 `pivot_confirmed`：任一级别出现新的已确认拐点（P2 规格 4.3）。"""

from __future__ import annotations

from contract import PivotLevel, PivotPoint
from market.sentinel.rules._pivot_context import context_kv, context_lines
from market.sentinel.rules._shared import fmt_age, raise_severity
from market.sentinel.texts import (
    PIVOT_KIND_LABELS,
    PIVOT_LEVEL_LABELS,
    TF_LABELS,
    fmt_mult,
    fmt_pct,
    fmt_usd,
)
from market.sentinel.types import Candidate, RuleCfg, Snapshot

__all__ = ["pivot_confirmed"]

RULE_ID = "pivot_confirmed"
_BUMPED_LEVEL = "large"


def _latest(level: PivotLevel) -> PivotPoint | None:
    return level.confirmed[-1] if level.confirmed else None


def _is_new(latest: PivotPoint, before: PivotPoint | None) -> bool:
    """比上一轮最新的那个更晚确认、且不是同一个极值，才算新拐点（状态重建造成的回退不算）。"""
    if before is None:
        return True
    same = (latest.kind, latest.extreme_ms) == (before.kind, before.extreme_ms)
    return not same and latest.confirmed_ms > before.confirmed_ms


def _lines(level: PivotLevel, point: PivotPoint, snapshot: Snapshot) -> tuple[str, ...]:
    frame, kind = TF_LABELS[level.timeframe], PIVOT_KIND_LABELS[point.kind]
    lines = [
        f"{frame} {kind} {fmt_usd(point.price)} 已确认："
        f"自该极值的回撤达到 {fmt_mult(level.n, 1)} ATR"
    ]
    if point.swing_pct is not None and point.swing_atr is not None:
        lines.append(
            f"相对上一个已确认拐点 {fmt_pct(point.swing_pct)}，折合 {fmt_mult(point.swing_atr)} ATR"
        )
    # `extreme_ms` 是极值所在 K 线的开盘时刻，不是极值出现的时刻：日线可差近一天，周线可差近七天
    where = f" {frame}" if frame.isascii() else frame
    lines.append(
        f"极值所在的{where} K 线始于 {fmt_age(snapshot.ts_ms - point.extreme_ms)}前，"
        f"确认于 {fmt_age(snapshot.ts_ms - point.confirmed_ms)}前"
    )
    return (*lines, *context_lines(point.context, snapshot.symbol))


def _candidate(
    level: PivotLevel, point: PivotPoint, snapshot: Snapshot, rule_cfg: RuleCfg
) -> Candidate:
    name, kind = PIVOT_LEVEL_LABELS[level.level], PIVOT_KIND_LABELS[point.kind]
    severity = rule_cfg.severity
    if level.level == _BUMPED_LEVEL:
        severity = raise_severity(severity)
    unit = "—" if level.unit_usd is None else fmt_usd(level.unit_usd)
    return Candidate(
        rule_id=RULE_ID,
        dir=-1 if point.kind == "high" else 1,
        severity=severity,
        title=f"{name}{kind}确认",
        lines=_lines(level, point, snapshot),
        kv=(
            ("级别", f"{name}（{TF_LABELS[level.timeframe]}）"),
            ("类型", kind),
            ("拐点价", fmt_usd(point.price)),
            ("波动单位", unit),
            ("确认倍数", f"{fmt_mult(level.n, 1)} ATR"),
            *context_kv(point.context, snapshot.symbol),
        ),
        dedup_key=f"{RULE_ID}:{level.level}:{point.kind}:{point.extreme_ms}",
        price=snapshot.price,
    )


def pivot_confirmed(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """任一级别出现新的已确认拐点：`pivots.levels[*].confirmed` 的最后一个与上一轮不同。

    高点确认 dir = -1，低点确认 dir = 1；大级别严重度升一档。
    没有上一轮、或任一轮缺 pivots 块时不出；最新拐点比上一轮的更早确认（状态被重建）也不出。
    拐点带着确认那一刻的盘面时，要点与明细里各写出有值的那几项；盘面只是说明，不影响触发。
    dedup_key：`pivot_confirmed:{small|mid|large}:{high|low}:{extreme_ms}`。
    """
    if prev_snapshot is None or snapshot.pivots is None or prev_snapshot.pivots is None:
        return []
    before = {level.level: _latest(level) for level in prev_snapshot.pivots.levels}
    out: list[Candidate] = []
    for level in snapshot.pivots.levels:
        latest = _latest(level)
        if latest is not None and _is_new(latest, before.get(level.level)):
            out.append(_candidate(level, latest, snapshot, rule_cfg))
    return out
