"""sentinelkit 测试共用的替身：一个与任何服务无关的假快照、规则配置、候选与事件。

假快照故意不带 `ts_ms` 与 `available`：引擎不许读快照的字段，读了这里就会失败。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import pytest

from contract import SENTINEL_CATS, SentinelCat, SentinelEvent, Severity, sentinel_event_id
from sentinelkit import Candidate, EngineCfg, Registry, RuleCfg, RuleSpec

T0 = 1_797_638_400_000  # 2026-12-19 00:00 UTC
MIN = 60_000
H = 3_600_000

Kind = Literal["alpha", "beta"]
ALL_KINDS: frozenset[Kind] = frozenset({"alpha", "beta"})


@dataclass(frozen=True, slots=True)
class FakeSnap:
    """假快照：只有一个「现在几点」和一个读数。"""

    now_ms: int
    level: float | None = None


Rule = Callable[[FakeSnap, FakeSnap | None, RuleCfg], list[Candidate]]


def candidate(
    rule_id: str = "above_line",
    key: str = "k",
    *,
    severity: Severity = "warn",
    direction: Literal[-1, 0, 1] = 1,
    title: str = "读数越线",
    price: float | None = 97_275.0,
) -> Candidate:
    return Candidate(
        rule_id=rule_id,
        dir=direction,
        severity=severity,
        title=title,
        lines=("第一行", "第二行"),
        kv=(("读数", "1.0"),),
        dedup_key=f"{rule_id}:{key}",
        price=price,
    )


def above_line(
    snapshot: FakeSnap, prev_snapshot: FakeSnap | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """示例规则：读数由线下到线上才出候选（没有上一轮不出）。"""
    line = rule_cfg.param("line")
    if snapshot.level is None or prev_snapshot is None or prev_snapshot.level is None:
        return []
    if prev_snapshot.level < line <= snapshot.level:
        return [candidate("above_line", f"{line:g}")]
    return []


def silent(snap: FakeSnap, prev: FakeSnap | None, rule_cfg: RuleCfg) -> list[Candidate]:
    return []


def spec(
    rule_id: str,
    evaluate: Rule = silent,
    *,
    cat: SentinelCat = "positioning",
    needs: frozenset[Kind] = frozenset(),
    params: frozenset[str] = frozenset(),
) -> RuleSpec[FakeSnap, Kind]:
    return RuleSpec(rule_id, cat, needs, params, evaluate)


def registry(*specs: RuleSpec[FakeSnap, Kind]) -> Registry[FakeSnap, Kind]:
    return Registry(
        specs
        or (
            spec("above_line", above_line, needs=frozenset({"alpha"}), params=frozenset({"line"})),
            spec("other_rule", cat="market"),
        )
    )


def rule_cfg(**changes: Any) -> dict[str, Any]:
    base = {
        "enabled": True,
        "severity": "warn",
        "dedup_s": 3600,
        "cooldown_s": 0,
        "notify": True,
        "params": {},
    }
    return {**base, **changes}


def raw_cfg(**changes: Any) -> dict[str, Any]:
    """一份合法的规则文件内容（对应 `registry()` 的两条规则）。"""
    any_channel = {"min_severity": None, "cats": None}
    base: dict[str, Any] = {
        "rule_version": "kit-test-v1",
        "engine": {
            "max_per_round": 8,
            "max_per_hour": 30,
            "retention_days": 30,
            "block_events": 40,
            "counts_window_h": 24,
            "recent_window_h": 48,
        },
        "categories": {cat: f"类别-{cat}" for cat in SENTINEL_CATS},
        "rules": {
            "above_line": rule_cfg(params={"line": 10.0}),
            "other_rule": rule_cfg(severity="info"),
        },
        "notify": {
            "retries": 3,
            "backoff_base_s": 1.0,
            "backoff_max_s": 30.0,
            "timeout_s": 5.0,
            "queue_max": 50,
            "channels": dict.fromkeys(("telegram", "feishu", "wecom"), any_channel),
        },
    }
    return {**base, **changes}


def engine_cfg(
    rules: dict[str, dict[str, Any]] | None = None,
    engine: dict[str, Any] | None = None,
    notify: dict[str, Any] | None = None,
) -> EngineCfg:
    """在 `raw_cfg()` 上按段覆盖。"""
    raw = raw_cfg()
    return EngineCfg.model_validate(
        {
            **raw,
            "rules": {**raw["rules"], **(rules or {})},
            "engine": {**raw["engine"], **(engine or {})},
            "notify": {**raw["notify"], **(notify or {})},
        }
    )


def event(
    rule_id: str = "above_line",
    key: str = "k",
    ts_ms: int = T0,
    *,
    severity: Severity = "warn",
    cat: SentinelCat = "positioning",
    direction: Literal[-1, 0, 1] = 1,
    title: str = "读数越线",
    lines: Sequence[str] = ("第一行", "第二行"),
    context: str | None = None,
    price: float | None = 97_275.0,
) -> SentinelEvent:
    dedup_key = f"{rule_id}:{key}"
    return SentinelEvent(
        id=sentinel_event_id(dedup_key, ts_ms),
        ts_ms=ts_ms,
        cat=cat,
        rule_id=rule_id,
        rule_version="kit-test-v1",
        dir=direction,
        severity=severity,
        price=price,
        title=title,
        lines=tuple(lines),
        context=context,
        kv=(("读数", "1.0"),),
        dedup_key=dedup_key,
    )


def events_named(caplog: pytest.LogCaptureFixture, name: str) -> list[dict[str, Any]]:
    """某个日志事件的全部结构化上下文，按出现顺序。"""
    return [dict(getattr(r, "ctx", {})) for r in caplog.records if r.getMessage() == name]
