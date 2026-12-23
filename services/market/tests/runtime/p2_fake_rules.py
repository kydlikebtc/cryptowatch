"""P2 运行时测试用的假哨兵规则（配合 `p2_fakes.FakeCalcs` 的假引擎）。

- 不在箱体里且有破位 → 每轮都出 `box_breakout` 候选（电平触发，靠引擎去重）；
- 新确认的拐点、新背离各出一个候选（边沿触发，与上一轮快照比）；
- 近两分钟强平额 ≥ `LIQ_USD` 出 `liq_burst`（只有线上有强平数据）。
"""

from __future__ import annotations

from typing import Any

from market.sentinel.registry import Registry, RuleSpec
from market.sentinel.types import Candidate, RuleCfg, Snapshot

MIN = 60_000
LIQ_USD = 1_000_000.0


def _cand(rule_id: str, key: str, snapshot: Snapshot, cfg: RuleCfg, title: str) -> Candidate:
    return Candidate(
        rule_id, 1, cfg.severity, title, (f"现价 {snapshot.price}",), (("键", key),),
        f"{rule_id}:{key}", snapshot.price,
    )  # fmt: skip


def _box_breakout(snapshot: Snapshot, prev: Snapshot | None, cfg: RuleCfg) -> list[Candidate]:
    """电平触发：只要处在破位后就每轮都出候选（同一个键），靠引擎去重。"""
    block = snapshot.range_block
    if block is None or block.range_4h.breakout is None:
        return []
    key = f"4h:{block.range_4h.breakout.brk_ms}"
    return [_cand("box_breakout", key, snapshot, cfg, "4H 箱体向上破位")]


def _pivot_confirmed(snapshot: Snapshot, prev: Snapshot | None, cfg: RuleCfg) -> list[Candidate]:
    if snapshot.pivots is None or prev is None or prev.pivots is None:
        return []
    before = {(lv.level, p.extreme_ms) for lv in prev.pivots.levels for p in lv.confirmed}
    return [
        _cand("pivot_confirmed", f"{lv.level}:{p.extreme_ms}", snapshot, cfg, "拐点确认")
        for lv in snapshot.pivots.levels
        for p in lv.confirmed
        if (lv.level, p.extreme_ms) not in before
    ]


def _cvd_divergence(snapshot: Snapshot, prev: Snapshot | None, cfg: RuleCfg) -> list[Candidate]:
    before = set() if prev is None else {d.key for d in prev.divergences}
    return [
        _cand("cvd_divergence", d.key, snapshot, cfg, "出现看跌背离")
        for d in snapshot.divergences
        if d.key not in before
    ]


def _liq_burst(snapshot: Snapshot, prev: Snapshot | None, cfg: RuleCfg) -> list[Candidate]:
    recent = [b for b in snapshot.liq if b.open_ms >= snapshot.ts_ms - 2 * MIN]
    total = sum(b.total_usd for b in recent)
    if total < LIQ_USD:
        return []
    return [_cand("liq_burst", str(recent[-1].open_ms), snapshot, cfg, "强平骤增")]


def fake_registry() -> Registry:
    """四条假规则：三条只要结构数据（回放可跑），一条要强平数据（回放里自动跳过）。"""
    structure: frozenset[Any] = frozenset({"structure"})
    return Registry(
        (
            RuleSpec("box_breakout", "structure", structure, frozenset(), _box_breakout),
            RuleSpec("pivot_confirmed", "structure", structure, frozenset(), _pivot_confirmed),
            RuleSpec("cvd_divergence", "positioning", structure, frozenset(), _cvd_divergence),
            RuleSpec("liq_burst", "market", frozenset({"liq"}), frozenset(), _liq_burst),
        )
    )
